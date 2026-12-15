param(
    [switch]$NoBrowser,
    [ValidateSet('sensenova', 'ollama')][string]$Backend = 'sensenova',
    [string]$Model = '',
    [string]$BaseUrl = '',
    [string]$Root = '',
    [ValidateRange(1024, 65535)][int]$M1Port = 18080,
    [ValidateRange(1024, 65535)][int]$WebPort = 18888
)

$ErrorActionPreference = 'Stop'
if ($M1Port -eq $WebPort) {
    throw "M1Port and WebPort must be different"
}
$defaultRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
if ([string]::IsNullOrWhiteSpace($Root)) {
    $root = $defaultRoot
} else {
    $root = (Resolve-Path -LiteralPath $Root).Path
}
if (-not (Test-Path -LiteralPath (Join-Path $root 'v2'))) {
    throw "Root does not contain v2: $root"
}
. (Join-Path $PSScriptRoot 'resolve-m1-jar.ps1')
$v2 = Join-Path $root 'v2'
if ([string]::IsNullOrWhiteSpace($Model)) {
    $Model = if ($Backend -eq 'ollama') { 'qwen3-gpu:latest' } else { 'sensenova-6.8-flash-lite' }
}
if ([string]::IsNullOrWhiteSpace($BaseUrl)) {
    $BaseUrl = if ($Backend -eq 'ollama') { 'http://127.0.0.1:11434/v1' } else { 'https://token.sensenova.cn/v1' }
}
$provider = if ($Backend -eq 'ollama') { 'ollama' } else { 'openai' }
$m1Base = "http://127.0.0.1:$M1Port"
$webBase = "http://127.0.0.1:$WebPort"
$webUrl = "$webBase/"
$webHealth = "$webBase/api/health"
$webReady = "$webBase/api/ready"
$m1Health = "$m1Base/health"
$logDir = Join-Path $root 'var\local-web'
New-Item -ItemType Directory -Path $logDir -Force | Out-Null

function Get-PortOwner([int]$Port) {
    try {
        $conn = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
            Select-Object -First 1
        if ($conn) { return [int]$conn.OwningProcess }
    } catch { }
    return 0
}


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

# /api/ready 在依赖不可用或人工停机时返回 503，Invoke-RestMethod 会抛异常；
# 尽量从错误响应体拿 reasons，便于启动脚本直接说明未就绪原因。
function Get-ReadyState([string]$url, [int]$seconds = 2) {
    try {
        return Invoke-RestMethod -Uri $url -TimeoutSec $seconds
    } catch {
        if ($_.ErrorDetails -and $_.ErrorDetails.Message) {
            try { return ($_.ErrorDetails.Message | ConvertFrom-Json) } catch { }
        }
        return $null
    }
}

function Test-Ready([string]$url) {
    $state = Get-ReadyState $url 2
    return [bool]($state -and $state.ready -eq $true)
}

function Wait-Ready([string]$url, [int]$seconds = 30) {
    $deadline = (Get-Date).AddSeconds($seconds)
    while ((Get-Date) -lt $deadline) {
        if (Test-Ready $url) { return $true }
        Start-Sleep -Milliseconds 500
    }
    return $false
}

function Format-ReadyFailure([string]$url) {
    $state = Get-ReadyState $url 2
    if ($state -and $state.reasons) {
        return ($state.reasons -join ',')
    }
    return 'no_response'
}

if (Test-Health $webHealth) {
    if (Test-Ready $webReady) {
        if (-not $NoBrowser) { Start-Process $webUrl }
        exit 0
    }
    # 已运行的 Web 可能还在预热模型；给一小段宽限，仍不就绪则明确报错，避免打开不可用页面。
    if (Wait-Ready $webReady 10) {
        if (-not $NoBrowser) { Start-Process $webUrl }
        exit 0
    }
    throw "Local web is running but not ready ($(Format-ReadyFailure $webReady)); see $logDir\web.err.log and /api/ready"
}

$webOwner = Get-PortOwner $WebPort
if ($webOwner -gt 0) {
    throw "Web port $WebPort is already in use by pid $webOwner; choose -WebPort or stop the process."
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
    $m1Owner = Get-PortOwner $M1Port
    if ($m1Owner -gt 0) {
        throw "M1 port $M1Port is already in use by pid $m1Owner; choose -M1Port or stop the process."
    }
    $jar = Resolve-BandiM1Jar -Root $root
    $java = (Get-Command java.exe -ErrorAction Stop).Source
    $m1Args = @(
        '-jar', $jar,
        '--port', "$M1Port",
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

. (Join-Path $PSScriptRoot 'resolve-python.ps1')
$python = Resolve-BandiPython -Root $root
if (-not $python) {
    throw 'No usable Python found; create v2\.venv or set BANDI_PYTHON.'
}

$env:BANDI_ROOT = $root
$env:BANDI_M1_URL = $m1Base
$env:BANDI_M1_MODE = 'http'
if ($Backend -eq 'sensenova') {
    if (-not $env:SENSENOVA_API_KEY) {
        $env:SENSENOVA_API_KEY = [Environment]::GetEnvironmentVariable('SENSENOVA_API_KEY', 'Machine')
    }
    if (-not $env:SENSENOVA_API_KEY) {
        throw "SENSENOVA_API_KEY is not set; use -Backend ollama for a local model, or configure the key first."
    }
}

$webArgs = @(
    '-m', 'bandi.local_web',
    '--port', "$WebPort",
    '--provider', $provider,
    '--model', $Model,
    '--base-url', $BaseUrl,
    '--m1-mode', 'http',
    '--max-turns', '12',
    '--exit-on-idle', '90'
)
if ($Backend -eq 'sensenova') {
    $webArgs += @('--api-key-env', 'SENSENOVA_API_KEY')
}
if ($m1Pid -gt 0) {
    $webArgs += @('--m1-pid', "$m1Pid")
}
$webProcess = $null
try {
    $webProcess = Start-Process -FilePath $python -ArgumentList $webArgs -WorkingDirectory $v2 `
        -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $logDir 'web.out.log') `
        -RedirectStandardError (Join-Path $logDir 'web.err.log') -PassThru
    if (-not (Wait-Ready $webReady 30)) {
        throw "Local web did not become ready ($(Format-ReadyFailure $webReady)); see $logDir\web.err.log and /api/ready"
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
