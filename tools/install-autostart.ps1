[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [ValidateSet('Status', 'Install', 'Uninstall')]
    [string]$Action = 'Status',
    [string]$Root = '',
    [string]$Python = '',
    [string]$Java = '',
    [switch]$IncludeFeishu,
    [ValidateSet('Auto', 'Task', 'Startup')]
    [string]$Mode = 'Auto',
    [string]$StartupDir = '',
    [int]$M1Port = 18080,
    [int]$WebPort = 18888,
    [string]$TaskPrefix = 'Bandi',
    [ValidateSet('sensenova', 'ollama')][string]$Backend = 'sensenova',
    [string]$Model = '',
    [string]$BaseUrl = '',
    [switch]$Apply
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'resolve-m1-jar.ps1')

# cmd.exe 在当前会话可能是 65001，也可能是 936；批处理用 UTF-8 + 显式 chcp，
# VBS 用 UTF-16 LE（WScript 对 Unicode 脚本支持稳定），避免中文路径被按错编码解析。
function Write-CmdFile([string]$Path, [string]$Content) {
    $normalized = ($Content -replace "`r`n", "`n") -replace "`n", "`r`n"
    [IO.File]::WriteAllText($Path, $normalized, (New-Object Text.UTF8Encoding($false)))
}

function Write-VbsFile([string]$Path, [string]$Content) {
    $normalized = ($Content -replace "`r`n", "`n") -replace "`n", "`r`n"
    [IO.File]::WriteAllText($Path, $normalized, [Text.Encoding]::Unicode)
}

if ([string]::IsNullOrWhiteSpace($Root)) {
    $Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
} else {
    $Root = (Resolve-Path -LiteralPath $Root).Path
}
$modeRequested = $Mode
if ($Mode -eq 'Auto') {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = [Security.Principal.WindowsPrincipal]::new($identity)
    $isAdmin = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    $Mode = if ($isAdmin) { 'Task' } else { 'Startup' }
    if ($Action -eq 'Install') {
        if ($isAdmin) {
            Write-Host '已检测到管理员权限，使用 Task 模式。'
        } else {
            Write-Host '未检测到管理员权限，使用 Startup 模式（登录后启动）。'
        }
    }
}
if ([string]::IsNullOrWhiteSpace($Model)) {
    $Model = if ($Backend -eq 'ollama') { 'qwen3-gpu:latest' } else { 'sensenova-6.8-flash-lite' }
}
if ([string]::IsNullOrWhiteSpace($BaseUrl)) {
    $BaseUrl = if ($Backend -eq 'ollama') { 'http://127.0.0.1:11434/v1' } else { 'https://token.sensenova.cn/v1' }
}
$webProvider = if ($Backend -eq 'ollama') { 'ollama' } else { 'openai' }
$apiKeyArg = if ($Backend -eq 'sensenova') { '--api-key-env SENSENOVA_API_KEY ' } else { '' }
$feishuKeyEnvLine = if ($Backend -eq 'sensenova') { 'set "FEISHU_AGENT_API_KEY_ENV=SENSENOVA_API_KEY"' } else { '' }
$v2 = Join-Path $Root 'v2'
$logDir = Join-Path $Root 'var\local-web'
$stateDir = Join-Path $Root 'var\autostart'
$m1Log = Join-Path $logDir 'autostart-m1.out.log'
$webLog = Join-Path $logDir 'autostart-web.out.log'
$feishuLog = Join-Path $Root 'var\feishu-uat\autostart-feishu.out.log'
$tokenPath = Join-Path $stateDir 'm1-token.txt'

$jar = Resolve-BandiM1Jar -Root $Root

if ([string]::IsNullOrWhiteSpace($Java)) {
    $javaExe = (Get-Command java.exe -ErrorAction Stop).Source
} else {
    $javaExe = (Resolve-Path -LiteralPath $Java).Path
}

if ([string]::IsNullOrWhiteSpace($Python)) {
    $pythonCandidates = @(
        'D:\develop\Python\python.exe',
        (Join-Path $Root 'v2\.venv\Scripts\python.exe')
    )
    $pythonExe = $null
    foreach ($candidate in $pythonCandidates) {
        if (Test-Path -LiteralPath $candidate) {
            $pythonExe = $candidate
            break
        }
    }
    if (-not $pythonExe) {
        $pythonExe = (Get-Command python.exe -ErrorAction Stop).Source
    }
} else {
    $pythonExe = (Resolve-Path -LiteralPath $Python).Path
}

if (-not (Test-Path -LiteralPath $v2)) {
    throw "v2 directory not found: $v2"
}

$taskM1 = "$TaskPrefix-M1"
$taskWeb = "$TaskPrefix-LocalWeb"
$taskFeishu = "$TaskPrefix-Feishu"

if ([string]::IsNullOrWhiteSpace($StartupDir)) {
    $startupRoot = [Environment]::GetFolderPath('Startup')
} else {
    $startupRoot = [IO.Path]::GetFullPath($StartupDir)
}
$startupM1 = Join-Path $startupRoot "$TaskPrefix-M1.vbs"
$startupWeb = Join-Path $startupRoot "$TaskPrefix-LocalWeb.vbs"
$startupFeishu = Join-Path $startupRoot "$TaskPrefix-Feishu.vbs"

function Get-TaskInfo([string]$Name) {
    return Get-ScheduledTask -TaskName $Name -ErrorAction SilentlyContinue
}

function New-Wrapper([string]$Name, [string]$Content) {
    $path = Join-Path $stateDir $Name
    if ($Apply -and $PSCmdlet.ShouldProcess($path, 'Write autostart wrapper')) {
        New-Item -ItemType Directory -Path $stateDir -Force | Out-Null
        New-Item -ItemType Directory -Path $logDir -Force | Out-Null
        if ($Name -eq 'feishu.cmd') {
            New-Item -ItemType Directory -Path (Split-Path -Parent $feishuLog) -Force | Out-Null
        }
        Write-CmdFile $path $Content
    }
    return $path
}

function Install-Task([string]$Name, [string]$Wrapper, [string]$Description) {
    $action = New-ScheduledTaskAction -Execute 'cmd.exe' -Argument ('/c "{0}"' -f $Wrapper) -WorkingDirectory $Root
    $trigger = New-ScheduledTaskTrigger -AtLogOn
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew
    $settings.ExecutionTimeLimit = 'PT0S'
    if ($Apply -and $PSCmdlet.ShouldProcess($Name, 'Register scheduled task')) {
        try {
            Register-ScheduledTask -TaskName $Name -Action $action -Trigger $trigger -Settings $settings -Description $Description -Force -ErrorAction Stop | Out-Null
        } catch {
            throw "计划任务注册失败：$($_.Exception.Message) 当前账户可能不是管理员；请改用 -Mode Startup，或用管理员账户运行。"
        }
        if (-not (Get-TaskInfo $Name)) {
            throw "scheduled task registration did not persist: $Name"
        }
        Write-Host "installed: $Name"
    } else {
        Write-Host "[dry-run] would register: $Name -> $Wrapper"
    }
}

function Install-Startup([string]$Name, [string]$Wrapper) {
    $path = Join-Path $startupRoot "$Name.vbs"
    $content = @"
Set sh = CreateObject("WScript.Shell")
sh.Run "cmd.exe /c " & Chr(34) & "$Wrapper" & Chr(34), 0, False
"@
    if ($Apply -and $PSCmdlet.ShouldProcess($path, 'Write startup launcher')) {
        New-Item -ItemType Directory -Path $startupRoot -Force | Out-Null
        Write-VbsFile $path $content
        Write-Host "installed startup: $path"
    } else {
        Write-Host "[dry-run] would write startup launcher: $path -> $Wrapper"
    }
}

function Uninstall-Startup([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path)) {
        Write-Host "not installed: $Path"
        return
    }
    if ($Apply -and $PSCmdlet.ShouldProcess($Path, 'Remove startup launcher')) {
        Remove-Item -LiteralPath $Path -Force
        Write-Host "removed: $Path"
    } else {
        Write-Host "[dry-run] would remove: $Path"
    }
}

function Uninstall-Task([string]$Name) {
    $existing = Get-TaskInfo $Name
    if (-not $existing) {
        Write-Host "not installed: $Name"
        return
    }
    if ($Apply -and $PSCmdlet.ShouldProcess($Name, 'Unregister scheduled task')) {
        Unregister-ScheduledTask -TaskName $Name -Confirm:$false
        Write-Host "removed: $Name"
    } else {
        Write-Host "[dry-run] would remove: $Name"
    }
}

if ($Action -eq 'Status') {
    $taskInstalled = [bool](Get-TaskInfo $taskM1) -or [bool](Get-TaskInfo $taskWeb) -or [bool](Get-TaskInfo $taskFeishu)
    [pscustomobject]@{
        root = $Root
        jar = $jar
        python = $pythonExe
        backend = $Backend
        model = $Model
        mode = $Mode
        mode_requested = $modeRequested
        startup_dir = $startupRoot
        m1_task = $(if (Get-TaskInfo $taskM1) { (Get-TaskInfo $taskM1).State } else { 'not-installed' })
        web_task = $(if (Get-TaskInfo $taskWeb) { (Get-TaskInfo $taskWeb).State } else { 'not-installed' })
        feishu_task = $(if (Get-TaskInfo $taskFeishu) { (Get-TaskInfo $taskFeishu).State } else { 'not-installed' })
        task_mode_installed = $taskInstalled
        startup_launchers = [pscustomobject]@{
            m1 = (Test-Path -LiteralPath $startupM1)
            web = (Test-Path -LiteralPath $startupWeb)
            feishu = (Test-Path -LiteralPath $startupFeishu)
        }
        wrappers = [pscustomobject]@{
            m1 = (Test-Path -LiteralPath (Join-Path $stateDir 'm1.cmd'))
            web = (Test-Path -LiteralPath (Join-Path $stateDir 'web.cmd'))
            feishu = (Test-Path -LiteralPath (Join-Path $stateDir 'feishu.cmd'))
        }
        token_configured = (Test-Path -LiteralPath $tokenPath)
    } | ConvertTo-Json -Depth 5
    exit 0
}

if ($Action -eq 'Uninstall') {
    if ($Mode -eq 'Task') {
        Uninstall-Task $taskM1
        Uninstall-Task $taskWeb
        Uninstall-Task $taskFeishu
    } else {
        Uninstall-Startup $startupM1
        Uninstall-Startup $startupWeb
        Uninstall-Startup $startupFeishu
    }
    if ($Apply -and $PSCmdlet.ShouldProcess($stateDir, 'Remove autostart wrappers')) {
        Remove-Item -LiteralPath $stateDir -Recurse -Force -ErrorAction SilentlyContinue
    } else {
        Write-Host "[dry-run] would remove wrappers: $stateDir"
    }
    exit 0
}

if ($Apply) {
    New-Item -ItemType Directory -Path $stateDir -Force | Out-Null
    $existingToken = if (Test-Path -LiteralPath $tokenPath) {
        (Get-Content -LiteralPath $tokenPath -Raw -ErrorAction SilentlyContinue).Trim()
    } else { '' }
    if ([string]::IsNullOrWhiteSpace($existingToken)) {
        Set-Content -LiteralPath $tokenPath -Value ([guid]::NewGuid().ToString('N')) -NoNewline -Encoding Default
        Write-Host "generated M1 token: $tokenPath"
    }
} else {
    Write-Host "[dry-run] would ensure M1 token file: $tokenPath"
}

$m1Wrapper = @"
@echo off
chcp 65001 >nul
cd /d "$Root"
set "BANDI_M1_TOKEN_FILE=$tokenPath"
for /f "usebackq delims=" %%T in ("%BANDI_M1_TOKEN_FILE%") do set "BANDI_M1_TOKEN=%%T"
"$javaExe" -jar "$jar" --port $M1Port --data "$(Join-Path $Root 'var\m1')" --contracts "$(Join-Path $Root 'vendor\m1-contract')" >> "$m1Log" 2>&1
"@

$webWrapper = @"
@echo off
chcp 65001 >nul
set "BANDI_ROOT=$Root"
set "BANDI_M1_URL=http://127.0.0.1:$M1Port"
set "BANDI_M1_MODE=http"
set "BANDI_M1_TOKEN_FILE=$tokenPath"
for /f "usebackq delims=" %%T in ("%BANDI_M1_TOKEN_FILE%") do set "BANDI_M1_TOKEN=%%T"
cd /d "$v2"
"$pythonExe" -m bandi.local_web --port $WebPort --provider $webProvider $apiKeyArg--model $Model --base-url $BaseUrl --m1-mode http --max-turns 12 >> "$webLog" 2>&1
"@

$m1Path = New-Wrapper 'm1.cmd' $m1Wrapper
$webPath = New-Wrapper 'web.cmd' $webWrapper
if ($Mode -eq 'Task') {
    Install-Task $taskM1 $m1Path 'Bandi M1 control plane (localhost)'
    Install-Task $taskWeb $webPath 'Bandi local web console (localhost)'
} else {
    Install-Startup $taskM1 $m1Path
    Install-Startup $taskWeb $webPath
}

if ($IncludeFeishu) {
    $feishuWrapper = @"
@echo off
chcp 65001 >nul
set "BANDI_ROOT=$Root"
set "BANDI_M1_URL=http://127.0.0.1:$M1Port"
set "BANDI_M1_MODE=http"
set "BANDI_M1_TOKEN_FILE=$tokenPath"
set "FEISHU_AGENT_PROVIDER=$webProvider"
set "FEISHU_AGENT_MODEL=$Model"
set "FEISHU_AGENT_BASE_URL=$BaseUrl"
$feishuKeyEnvLine
for /f "usebackq delims=" %%T in ("%BANDI_M1_TOKEN_FILE%") do set "BANDI_M1_TOKEN=%%T"
cd /d "$v2"
"$pythonExe" -m bandi.feishu.service >> "$feishuLog" 2>&1
"@
    $feishuPath = New-Wrapper 'feishu.cmd' $feishuWrapper
    if ($Mode -eq 'Task') {
        Install-Task $taskFeishu $feishuPath 'Bandi Feishu service (requires FEISHU_* env)'
    } else {
        Install-Startup $taskFeishu $feishuPath
    }
}

Write-Host 'done. M1 token is stored under var\autostart; other secrets must be configured in the service account environment.'
