param(
    [switch]$NoBrowser
)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$v2 = Join-Path $root 'v2'
$webUrl = 'http://127.0.0.1:18888/'
$webHealth = 'http://127.0.0.1:18888/api/health'
$m1Health = 'http://127.0.0.1:18080/health'
$logDir = Join-Path $root 'var\local-web'
New-Item -ItemType Directory -Path $logDir -Force | Out-Null

function Test-Health([string]$url, [int]$seconds = 2) {
    try {
        $response = Invoke-RestMethod -Uri $url -TimeoutSec $seconds
        return ($response.status -eq 'ok')
    } catch {
        return $false
    }
}

function Wait-Health([string]$url, [int]$seconds = 30) {
    $deadline = (Get-Date).AddSeconds($seconds)
    while ((Get-Date) -lt $deadline) {
        if (Test-Health $url 2) { return $true }
        Start-Sleep -Milliseconds 500
    }
    return $false
}

if (Test-Health $webHealth) {
    if (-not $NoBrowser) { Start-Process $webUrl }
    exit 0
}

$tokenFile = Join-Path $root 'var\autostart\m1-token.txt'
if (-not $env:BANDI_M1_TOKEN -and (Test-Path -LiteralPath $tokenFile)) {
    $env:BANDI_M1_TOKEN = (Get-Content -LiteralPath $tokenFile -Raw).Trim()
}

if (-not $env:BANDI_M1_TOKEN) {
    if (Test-Health $m1Health) {
        throw "M1 is already running but BANDI_M1_TOKEN is not set; set the same token used by M1 and retry."
    }
    $env:BANDI_M1_TOKEN = [guid]::NewGuid().ToString('N')
}

$m1Pid = 0

if (-not (Test-Health $m1Health)) {
    $jar = Join-Path $root 'm1\target\m1.jar'
    if (-not (Test-Path -LiteralPath $jar)) {
        $jar = Join-Path $root 'var\releases\v1.0.0-rc.6\m1.jar'
    }
    if (-not (Test-Path -LiteralPath $jar)) {
        $jar = Join-Path $root 'var\releases\v1.0.0-rc.5\m1.jar'
    }
    if (-not (Test-Path -LiteralPath $jar)) {
        $jar = Join-Path $root 'var\releases\v1.0.0-rc.4\m1.jar'
    }
    if (-not (Test-Path -LiteralPath $jar)) {
        $jar = Join-Path $root 'var\releases\v1.0.0-rc.3\m1.jar'
    }
    if (-not (Test-Path -LiteralPath $jar)) {
        $jar = Join-Path $root 'var\releases\v1.0.0-rc.2\m1.jar'
    }
    if (-not (Test-Path -LiteralPath $jar)) {
        $jar = Join-Path $root 'var\releases\v1.0.0-rc.1\m1.jar'
    }
    if (-not (Test-Path -LiteralPath $jar)) {
        throw "M1 jar not found under m1\target or var\releases"
    }
    $java = (Get-Command java.exe -ErrorAction Stop).Source
    $m1Args = @(
        '-jar', $jar,
        '--port', '18080',
        '--data', (Join-Path $root 'var\m1'),
        '--contracts', (Join-Path $root 'vendor\m1-contract')
    )
    $m1Process = Start-Process -FilePath $java -ArgumentList $m1Args -WorkingDirectory $root `
        -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $logDir 'm1.out.log') `
        -RedirectStandardError (Join-Path $logDir 'm1.err.log') -PassThru
    $m1Pid = $m1Process.Id
    if (-not (Wait-Health $m1Health 30)) {
        if ($m1Pid -gt 0) {
            Stop-Process -Id $m1Pid -Force -ErrorAction SilentlyContinue
        }
        throw "M1 failed to start; see $logDir\m1.err.log"
    }
}

$python = 'D:\develop\Python\python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    $python = (Get-Command python.exe -ErrorAction Stop).Source
}

$env:BANDI_ROOT = $root
$env:BANDI_M1_URL = 'http://127.0.0.1:18080'
$env:BANDI_M1_MODE = 'http'
if (-not $env:SENSENOVA_API_KEY) {
    $env:SENSENOVA_API_KEY = [Environment]::GetEnvironmentVariable('SENSENOVA_API_KEY', 'Machine')
}

$webArgs = @(
    '-m', 'bandi.local_web',
    '--port', '18888',
    '--provider', 'openai',
    '--api-key-env', 'SENSENOVA_API_KEY',
    '--model', 'sensenova-6.8-flash-lite',
    '--base-url', 'https://token.sensenova.cn/v1',
    '--m1-mode', 'http',
    '--max-turns', '12',
    '--exit-on-idle', '90'
)
if ($m1Pid -gt 0) {
    $webArgs += @('--m1-pid', "$m1Pid")
}
$webProcess = $null
try {
    $webProcess = Start-Process -FilePath $python -ArgumentList $webArgs -WorkingDirectory $v2 `
        -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $logDir 'web.out.log') `
        -RedirectStandardError (Join-Path $logDir 'web.err.log') -PassThru
    if (-not (Wait-Health $webHealth 30)) {
        throw "Local web failed to start; see $logDir\web.err.log"
    }
} catch {
    if ($webProcess -and -not $webProcess.HasExited) {
        Stop-Process -Id $webProcess.Id -Force -ErrorAction SilentlyContinue
    }
    if ($m1Pid -gt 0) {
        Stop-Process -Id $m1Pid -Force -ErrorAction SilentlyContinue
    }
    throw
}

if (-not $NoBrowser) { Start-Process $webUrl }
