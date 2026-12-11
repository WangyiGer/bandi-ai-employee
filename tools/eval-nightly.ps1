param(
    [string]$Model = "qwen3-gpu:latest",
    [int]$Trials = 3,
    [double]$MinPassRate = 0.9,
    [string]$Python = "python",
    [string]$Java = "java",
    [string]$M1Jar = "",
    [int]$Port = 18098,
    [string[]]$Cases = @()
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$m1Jar = if ($M1Jar) { $M1Jar } else { Join-Path $root "m1\target\m1.jar" }
if (-not (Test-Path -LiteralPath $m1Jar)) {
    throw "m1.jar not found: $m1Jar (run mvn package first)"
}
$data = Join-Path $root "var\eval\m1data-$stamp"
$out = Join-Path $root "var\eval\nightly-$stamp.json"
$work = Join-Path $root "var\eval\runs\nightly-$stamp"
New-Item -ItemType Directory -Force -Path $data | Out-Null
$listener = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($listener) { throw "port $Port is already in use by pid $($listener.OwningProcess)" }

$env:BANDI_M1_TOKEN = [guid]::NewGuid().ToString("N")
$env:BANDI_M1_DAILY_BUDGET_MICRO_USD = "0"
$env:BANDI_M1_MONTHLY_BUDGET_MICRO_USD = "0"
$env:BANDI_M1_AGENT_DAILY_BUDGET_MICRO_USD = "0"
$env:BANDI_M1_URL = "http://127.0.0.1:$Port"
$env:JDK_JAVA_OPTIONS = "--add-opens java.base/java.lang.invoke=ALL-UNNAMED -Dfile.encoding=UTF-8"

$m1 = Start-Process -FilePath $Java -ArgumentList @(
    "-jar", $m1Jar,
    "--port", "$Port",
    "--data", $data,
    "--contracts", (Join-Path $root "vendor\m1-contract")
) -WindowStyle Hidden -PassThru `
  -RedirectStandardOutput (Join-Path $data "m1.out.log") `
  -RedirectStandardError (Join-Path $data "m1.err.log")

try {
    $health = $null
    for ($i = 0; $i -lt 40; $i++) {
        Start-Sleep -Milliseconds 500
        try {
            $health = Invoke-RestMethod "$($env:BANDI_M1_URL)/health" -TimeoutSec 2
            break
        } catch {
            # wait for the jar to bind
        }
    }
    if (-not $health -or $health.status -ne "ok") {
        throw "M1 health check failed; see $data\m1.err.log"
    }

    Push-Location (Join-Path $root "v2")
    try {
        $evalArgs = @(
            "-m", "bandi.eval",
            "--provider", "ollama", "--model", $Model,
            "--trials", "$Trials",
            "--m1-mode", "http", "--m1-url", $env:BANDI_M1_URL,
            "--budget", "200000",
            "--out", $out, "--work-root", $work,
            "--min-pass-rate", "$MinPassRate"
        )
        foreach ($case in $Cases) {
            $evalArgs += @("--case", $case)
        }
        & $Python @evalArgs
        $code = $LASTEXITCODE
    } finally {
        Pop-Location
    }
    Write-Output "nightly report: $out"
    exit $code
} finally {
    $conn = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
    if ($conn) { Stop-Process -Id $conn.OwningProcess -Force -ErrorAction SilentlyContinue }
    if ($m1 -and -not $m1.HasExited) { Stop-Process -Id $m1.Id -Force -ErrorAction SilentlyContinue }
}
