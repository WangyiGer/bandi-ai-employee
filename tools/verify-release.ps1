param(
    [Parameter(Mandatory = $true)][string]$PackageZip,
    [int]$Port = 18089
)
$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
$work = Join-Path $repoRoot "var\verify-release"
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

    $src = Join-Path $work "src"
    Expand-Archive -LiteralPath (Join-Path $pkg.FullName "bandi-src.zip") -DestinationPath $src
    $sourceHash = (Get-FileHash -LiteralPath (Join-Path $pkg.FullName "bandi-src.zip") -Algorithm SHA256).Hash

    Push-Location (Join-Path $src "v2")
    try {
        $validateOutput = & python -m bandi.ops validate 2>&1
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
        [pscustomobject]@{
            ok = $true
            package = (Resolve-Path -LiteralPath $PackageZip).Path
            source_sha256 = $sourceHash
            contract_validate = "ok"
            m1_status = $health.status
            contract_version = $health.contract_version
        } | ConvertTo-Json -Compress
    } finally {
        $conn = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
        if ($conn) { Stop-Process -Id $conn.OwningProcess -Force -ErrorAction SilentlyContinue }
        if ($m1 -and -not $m1.HasExited) { Stop-Process -Id $m1.Id -Force -ErrorAction SilentlyContinue }
    }
} finally {
    Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
}
