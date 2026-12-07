[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [ValidateSet('Status', 'Install', 'Uninstall')]
    [string]$Action = 'Status',
    [string]$Root = '',
    [string]$Python = '',
    [string]$Java = '',
    [switch]$IncludeFeishu,
    [int]$M1Port = 18080,
    [int]$WebPort = 18888,
    [string]$TaskPrefix = 'Bandi',
    [switch]$Apply
)

$ErrorActionPreference = 'Stop'

if ([string]::IsNullOrWhiteSpace($Root)) {
    $Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
} else {
    $Root = (Resolve-Path -LiteralPath $Root).Path
}
$v2 = Join-Path $Root 'v2'
$logDir = Join-Path $Root 'var\local-web'
$stateDir = Join-Path $Root 'var\autostart'
$m1Log = Join-Path $logDir 'autostart-m1.out.log'
$webLog = Join-Path $logDir 'autostart-web.out.log'
$feishuLog = Join-Path $Root 'var\feishu-uat\autostart-feishu.out.log'

$jar = Join-Path $Root 'm1\target\m1.jar'
if (-not (Test-Path -LiteralPath $jar)) {
    $jar = Join-Path $Root 'var\releases\v1.0.0-rc.3\m1.jar'
}
if (-not (Test-Path -LiteralPath $jar)) {
    $jar = Join-Path $Root 'var\releases\v1.0.0-rc.2\m1.jar'
}
if (-not (Test-Path -LiteralPath $jar)) {
    throw "M1 jar not found under m1\target or var\releases"
}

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
        Set-Content -LiteralPath $path -Value $Content -Encoding Default
    }
    return $path
}

function Install-Task([string]$Name, [string]$Wrapper, [string]$Description) {
    $action = New-ScheduledTaskAction -Execute 'cmd.exe' -Argument ('/c "{0}"' -f $Wrapper) -WorkingDirectory $Root
    $trigger = New-ScheduledTaskTrigger -AtLogOn
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew
    $settings.ExecutionTimeLimit = 'PT0S'
    if ($Apply -and $PSCmdlet.ShouldProcess($Name, 'Register scheduled task')) {
        Register-ScheduledTask -TaskName $Name -Action $action -Trigger $trigger -Settings $settings -Description $Description -Force | Out-Null
        Write-Host "installed: $Name"
    } else {
        Write-Host "[dry-run] would register: $Name -> $Wrapper"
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
    [pscustomobject]@{
        root = $Root
        jar = $jar
        python = $pythonExe
        m1_task = $(if (Get-TaskInfo $taskM1) { (Get-TaskInfo $taskM1).State } else { 'not-installed' })
        web_task = $(if (Get-TaskInfo $taskWeb) { (Get-TaskInfo $taskWeb).State } else { 'not-installed' })
        feishu_task = $(if (Get-TaskInfo $taskFeishu) { (Get-TaskInfo $taskFeishu).State } else { 'not-installed' })
        wrappers = [pscustomobject]@{
            m1 = (Test-Path -LiteralPath (Join-Path $stateDir 'm1.cmd'))
            web = (Test-Path -LiteralPath (Join-Path $stateDir 'web.cmd'))
            feishu = (Test-Path -LiteralPath (Join-Path $stateDir 'feishu.cmd'))
        }
    } | ConvertTo-Json -Depth 5
    exit 0
}

if ($Action -eq 'Uninstall') {
    Uninstall-Task $taskM1
    Uninstall-Task $taskWeb
    Uninstall-Task $taskFeishu
    if ($Apply -and $PSCmdlet.ShouldProcess($stateDir, 'Remove autostart wrappers')) {
        Remove-Item -LiteralPath $stateDir -Recurse -Force -ErrorAction SilentlyContinue
    } else {
        Write-Host "[dry-run] would remove wrappers: $stateDir"
    }
    exit 0
}

$m1Wrapper = @"
@echo off
cd /d "$Root"
"$javaExe" -jar "$jar" --port $M1Port --data "$(Join-Path $Root 'var\m1')" --contracts "$(Join-Path $Root 'vendor\m1-contract')" >> "$m1Log" 2>&1
"@

$webWrapper = @"
@echo off
set "BANDI_ROOT=$Root"
set "BANDI_M1_URL=http://127.0.0.1:$M1Port"
set "BANDI_M1_MODE=http"
cd /d "$v2"
"$pythonExe" -m bandi.local_web --port $WebPort --provider openai --api-key-env SENSENOVA_API_KEY --model sensenova-6.8-flash-lite --base-url https://token.sensenova.cn/v1 --m1-mode http --max-turns 12 >> "$webLog" 2>&1
"@

$m1Path = New-Wrapper 'm1.cmd' $m1Wrapper
$webPath = New-Wrapper 'web.cmd' $webWrapper
Install-Task $taskM1 $m1Path 'Bandi M1 control plane (localhost)'
Install-Task $taskWeb $webPath 'Bandi local web console (localhost)'

if ($IncludeFeishu) {
    $feishuWrapper = @"
@echo off
set "BANDI_ROOT=$Root"
set "BANDI_M1_URL=http://127.0.0.1:$M1Port"
set "BANDI_M1_MODE=http"
cd /d "$v2"
"$pythonExe" -m bandi.feishu.service >> "$feishuLog" 2>&1
"@
    $feishuPath = New-Wrapper 'feishu.cmd' $feishuWrapper
    Install-Task $taskFeishu $feishuPath 'Bandi Feishu service (requires FEISHU_* env)'
}

Write-Host 'done. Secrets must be configured in the service account environment; this script never writes them.'
