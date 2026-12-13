param(
    [switch]$CheckOnly,
    [switch]$Stop,
    [string]$EnvFile = '',
    [ValidateSet('sensenova', 'ollama')][string]$Backend = '',
    [string]$Model = '',
    [string]$BaseUrl = '',
    [string]$Root = '',
    [ValidateRange(1024, 65535)][int]$M1Port = 18080
)

$ErrorActionPreference = 'Stop'
$defaultRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
if ([string]::IsNullOrWhiteSpace($Root)) {
    $root = $defaultRoot
} else {
    $root = (Resolve-Path -LiteralPath $Root).Path
}
if (-not (Test-Path -LiteralPath (Join-Path $root 'v2'))) {
    throw "Root does not contain v2: $root"
}
if ($Backend) {
    $backendProvider = if ($Backend -eq 'ollama') { 'ollama' } else { 'openai' }
    Set-Item -Path 'Env:FEISHU_AGENT_PROVIDER' -Value $backendProvider
}
if (-not [string]::IsNullOrWhiteSpace($Model)) {
    Set-Item -Path 'Env:FEISHU_AGENT_MODEL' -Value $Model
}
if (-not [string]::IsNullOrWhiteSpace($BaseUrl)) {
    Set-Item -Path 'Env:FEISHU_AGENT_BASE_URL' -Value $BaseUrl
}
. (Join-Path $PSScriptRoot 'resolve-m1-jar.ps1')
$v2 = Join-Path $root 'v2'
$logDir = Join-Path $root 'var\feishu-uat'
$pidFile = Join-Path $logDir 'service.pid'
$outLog = Join-Path $logDir 'service-agent.log'
$errLog = Join-Path $logDir 'service-agent.err.log'
$m1Base = "http://127.0.0.1:$M1Port"
$m1Health = "$m1Base/health"
New-Item -ItemType Directory -Path $logDir -Force | Out-Null
if ([string]::IsNullOrWhiteSpace($EnvFile)) { $EnvFile = Join-Path $logDir '.env' }
if (Test-Path -LiteralPath $EnvFile) {
    Get-Content -LiteralPath $EnvFile | ForEach-Object {
        $line = $_.Trim()
        if (-not $line -or $line.StartsWith('#')) { return }
        if ($line -match '^([A-Za-z_][A-Za-z0-9_]*)=(.*)$') {
            $name = $Matches[1]
            $value = $Matches[2].Trim().Trim('"').Trim("'")
            if ([string]::IsNullOrWhiteSpace([Environment]::GetEnvironmentVariable($name, 'Process'))) {
                Set-Item -Path "Env:$name" -Value $value
            }
        }
    }
}

function Get-ServiceProcess {
    if (-not (Test-Path -LiteralPath $pidFile)) { return $null }
    $raw = (Get-Content -LiteralPath $pidFile -ErrorAction SilentlyContinue | Select-Object -First 1)
    $servicePid = 0
    if (-not [int]::TryParse([string]$raw, [ref]$servicePid)) { return $null }
    # 先做一次便宜的进程存在检查，避免陈旧 pid 文件触发数秒的 CIM 查询。
    if (-not (Get-Process -Id $servicePid -ErrorAction SilentlyContinue)) { return $null }
    $proc = Get-CimInstance Win32_Process -Filter "ProcessId=$servicePid" -ErrorAction SilentlyContinue
    if (-not $proc) { return $null }
    if ($proc.CommandLine -notmatch 'bandi\.feishu\.service') { return $null }
    return $proc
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

function Test-LarkPython([string]$exe) {
    if ([string]::IsNullOrWhiteSpace($exe) -or -not (Test-Path -LiteralPath $exe)) { return $false }
    try {
        $probe = 'import importlib.util,sys;sys.exit(0 if importlib.util.find_spec("lark_oapi") else 1)'
        & $exe -c $probe 2>$null | Out-Null
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    }
}

function Find-LarkPython {
    $candidates = @()
    $preferred = [Environment]::GetEnvironmentVariable('BANDI_PYTHON', 'Process')
    if (-not [string]::IsNullOrWhiteSpace($preferred)) { $candidates += $preferred }
    $candidates += (Join-Path $root 'v2\.venv\Scripts\python.exe')
    $cmd = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($cmd) { $candidates += $cmd.Source }
    $candidates += 'D:\develop\Python\python.exe'
    foreach ($candidate in ($candidates | Where-Object { $_ } | Select-Object -Unique)) {
        if (Test-LarkPython $candidate) { return $candidate }
    }
    return $null
}

function Show-Missing([string[]]$names) {
    $missing = @($names | Where-Object { [string]::IsNullOrWhiteSpace([Environment]::GetEnvironmentVariable($_, 'Process')) })
    if ($missing.Count -gt 0) {
        Write-Host ("缺少环境变量：" + ($missing -join '、'))
        Write-Host '请先在当前 PowerShell 会话中设置；脚本不会保存或打印密钥。'
        return $true
    }
    return $false
}

$agentProvider = [Environment]::GetEnvironmentVariable('FEISHU_AGENT_PROVIDER', 'Process')
if ([string]::IsNullOrWhiteSpace($agentProvider)) {
    $agentProvider = 'openai'
    Set-Item -Path 'Env:FEISHU_AGENT_PROVIDER' -Value $agentProvider
}
if ($agentProvider -eq 'ollama') {
    $defaults = @{
        FEISHU_AGENT_MODEL = 'qwen3:4b'
        FEISHU_AGENT_BASE_URL = 'http://127.0.0.1:11434/v1'
    }
} else {
    $defaults = @{
        FEISHU_AGENT_MODEL = 'sensenova-6.8-flash-lite'
        FEISHU_AGENT_BASE_URL = 'https://token.sensenova.cn/v1'
        FEISHU_AGENT_API_KEY_ENV = 'SENSENOVA_API_KEY'
    }
}
foreach ($name in $defaults.Keys) {
    if ([string]::IsNullOrWhiteSpace([Environment]::GetEnvironmentVariable($name, 'Process'))) {
        Set-Item -Path "Env:$name" -Value $defaults[$name]
    }
}

if ($Stop) {
    $proc = Get-ServiceProcess
    if ($proc) {
        Stop-Process -Id $proc.ProcessId -Force
        Write-Host "已停止飞书服务 PID $($proc.ProcessId)"
    } else {
        Write-Host '飞书服务未运行'
    }
    Remove-Item -LiteralPath $pidFile -Force -ErrorAction SilentlyContinue
    exit 0
}

$missing = @()
foreach ($name in @('FEISHU_APP_ID', 'FEISHU_APP_SECRET', 'FEISHU_OPERATOR_ALLOWLIST')) {
    if ([string]::IsNullOrWhiteSpace([Environment]::GetEnvironmentVariable($name, 'Process'))) {
        $missing += $name
    }
}
if ($agentProvider -eq 'openai') {
    $apiKeyEnv = [Environment]::GetEnvironmentVariable('FEISHU_AGENT_API_KEY_ENV', 'Process')
    if ($apiKeyEnv -and [string]::IsNullOrWhiteSpace([Environment]::GetEnvironmentVariable($apiKeyEnv, 'Process'))) {
        $missing += $apiKeyEnv
    }
}
if ($missing.Count -gt 0) {
    Show-Missing $missing | Out-Null
    exit 1
}

$existing = Get-ServiceProcess
if ($existing) {
    Write-Host "飞书服务已在运行 PID $($existing.ProcessId)"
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

if ($CheckOnly) {
    $python = Find-LarkPython
    if (-not $python) {
        Write-Host '未找到安装 lark-oapi 的 Python；请先创建 v2\.venv 并安装 v2\requirements.txt。'
        exit 1
    }
    Write-Host "飞书服务配置检查通过（未启动；Python: $python；M1: $m1Base）"
    exit 0
}

if (-not (Test-Health $m1Health)) {
    $jar = Resolve-BandiM1Jar -Root $root
    $java = (Get-Command java.exe -ErrorAction Stop).Source
    $m1Args = @(
        '-jar', $jar,
        '--port', "$M1Port",
        '--data', (Join-Path $root 'var\m1'),
        '--contracts', (Join-Path $root 'vendor\m1-contract')
    )
    Start-Process -FilePath $java -ArgumentList $m1Args -WorkingDirectory $root `
        -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $logDir 'm1.out.log') `
        -RedirectStandardError (Join-Path $logDir 'm1.err.log') | Out-Null
    if (-not (Wait-Health $m1Health 30)) {
        throw "M1 failed to start; see $logDir\m1.err.log"
    }
}

$python = Find-LarkPython
if (-not $python) {
    Write-Host '未找到安装 lark-oapi 的 Python；请先创建 v2\.venv 并安装 v2\requirements.txt。'
    exit 1
}

if (Test-Path -LiteralPath $outLog) { Copy-Item -LiteralPath $outLog -Destination "$outLog.prev" -Force }
if (Test-Path -LiteralPath $errLog) { Copy-Item -LiteralPath $errLog -Destination "$errLog.prev" -Force }
Set-Content -LiteralPath $outLog -Value ''
Set-Content -LiteralPath $errLog -Value ''

$env:BANDI_ROOT = $root
$env:BANDI_VAR = $logDir
$env:BANDI_M1_URL = $m1Base
$env:BANDI_M1_MODE = 'http'

$proc = Start-Process -FilePath $python -ArgumentList @('-m', 'bandi.feishu.service') `
    -WorkingDirectory $v2 `
    -WindowStyle Hidden `
    -RedirectStandardOutput $outLog `
    -RedirectStandardError $errLog `
    -PassThru
Set-Content -LiteralPath $pidFile -Value $proc.Id

$deadline = (Get-Date).AddSeconds(25)
$online = $false
while ((Get-Date) -lt $deadline) {
    if ($proc.HasExited) { break }
    if (Test-Path -LiteralPath $errLog) {
        $tail = Get-Content -LiteralPath $errLog -Tail 30 -ErrorAction SilentlyContinue
        if ($tail -match 'feishu long connection starting|connected to wss://') {
            $online = $true
            break
        }
    }
    Start-Sleep -Milliseconds 500
}

if (-not $online) {
    Write-Host "飞书服务未确认上线，PID $($proc.Id)；请查看 $errLog"
    if (Test-Path -LiteralPath $errLog) { Get-Content -LiteralPath $errLog -Tail 30 }
    exit 1
}

Write-Host "飞书服务已启动 PID $($proc.Id)"
Write-Host "日志：$outLog"
