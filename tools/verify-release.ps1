param(
    [Parameter(Mandatory = $true)][string]$PackageZip,
    [int]$Port = 18089,
    [string]$Python = '',
    [string]$OutFile = ''
)
$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
$work = Join-Path $repoRoot "var\verify-release"
if ([string]::IsNullOrWhiteSpace($Python)) {
    $venvPython = Join-Path $repoRoot "v2\.venv\Scripts\python.exe"
    $Python = if (Test-Path -LiteralPath $venvPython) {
        $venvPython
    } else {
        (Get-Command python.exe -ErrorAction Stop).Source
    }
}
$listener = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($listener) { throw "port $Port is already in use by pid $($listener.OwningProcess)" }
if (Test-Path -LiteralPath $work) { Remove-Item -LiteralPath $work -Recurse -Force }
New-Item -ItemType Directory -Force -Path $work | Out-Null

try {
    Expand-Archive -LiteralPath $PackageZip -DestinationPath $work
    $pkg = Get-ChildItem -LiteralPath $work -Directory | Select-Object -First 1
    if (-not $pkg -or -not (Test-Path -LiteralPath (Join-Path $pkg.FullName "m1.jar"))) {
        throw "package does not contain m1.jar"
    }
    if (-not (Test-Path -LiteralPath (Join-Path $pkg.FullName "bandi-src.zip"))) {
        throw "package does not contain bandi-src.zip"
    }

    $src = Join-Path $pkg.FullName "src"
    Expand-Archive -LiteralPath (Join-Path $pkg.FullName "bandi-src.zip") -DestinationPath $src
    $sourceHash = (Get-FileHash -LiteralPath (Join-Path $pkg.FullName "bandi-src.zip") -Algorithm SHA256).Hash

    # 源码包解压到候选包根目录的 src 子目录；验证脚本必须能解析到包根 m1.jar。
    . (Join-Path $src "tools\resolve-m1-jar.ps1")
    $oldJar = $env:BANDI_M1_JAR
    Remove-Item Env:\BANDI_M1_JAR -ErrorAction SilentlyContinue
    try {
        $resolvedJar = (Resolve-Path -LiteralPath (Resolve-BandiM1Jar -Root $src)).Path
    } finally {
        if (-not [string]::IsNullOrWhiteSpace($oldJar)) { $env:BANDI_M1_JAR = $oldJar }
    }
    $expectedJar = (Resolve-Path -LiteralPath (Join-Path $pkg.FullName "m1.jar")).Path
    if ($resolvedJar -ne $expectedJar) {
        throw "M1 jar resolver returned $resolvedJar, expected package root $expectedJar"
    }

    Push-Location (Join-Path $src "v2")
    try {
        $validateOutput = & $Python -m bandi.ops validate 2>&1
        $validateExit = $LASTEXITCODE
    } finally {
        Pop-Location
    }
    if ($validateExit -ne 0) {
        throw "bandi.ops validate failed (exit $validateExit): $($validateOutput | Select-Object -Last 20)"
    }

    $data = Join-Path $work "m1data"
    New-Item -ItemType Directory -Force -Path $data | Out-Null
    if (-not $env:BANDI_M1_TOKEN) {
        $env:BANDI_M1_TOKEN = [guid]::NewGuid().ToString('N')
    }
    $m1 = Start-Process -FilePath "java" -ArgumentList @(
        "-jar", (Join-Path $pkg.FullName "m1.jar"),
        "--port", "$Port",
        "--data", $data,
        "--contracts", (Join-Path $src "vendor\m1-contract")
    ) -WindowStyle Hidden -PassThru

    try {
        $health = $null
        for ($i = 0; $i -lt 30; $i++) {
            Start-Sleep -Milliseconds 500
            try {
                $health = Invoke-RestMethod "http://127.0.0.1:$Port/health" -TimeoutSec 2
                break
            } catch {
                # wait for the jar to bind
            }
        }
        if (-not $health -or $health.status -ne "ok") {
            throw "M1 health check failed: $($health | ConvertTo-Json -Compress)"
        }
        $result = [pscustomobject]@{
            ok = $true
            package = (Resolve-Path -LiteralPath $PackageZip).Path
            source_sha256 = $sourceHash
            package_jar = $resolvedJar
            contract_validate = "ok"
            m1_status = $health.status
            contract_version = $health.contract_version
        }
        if (-not [string]::IsNullOrWhiteSpace($OutFile)) {
            $outPath = [IO.Path]::GetFullPath($OutFile)
            New-Item -ItemType Directory -Path (Split-Path -Parent $outPath) -Force | Out-Null
            $result | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $outPath -Encoding UTF8
        }
        $result | ConvertTo-Json -Compress
    } finally {
        $conn = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
        if ($conn) { Stop-Process -Id $conn.OwningProcess -Force -ErrorAction SilentlyContinue }
        if ($m1 -and -not $m1.HasExited) { Stop-Process -Id $m1.Id -Force -ErrorAction SilentlyContinue }
    }
} finally {
    Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
}
