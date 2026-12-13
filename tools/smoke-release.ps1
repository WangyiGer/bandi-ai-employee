param(
    [Parameter(Mandatory = $true)][string]$PackageZip,
    [string]$WorkDir = '',
    [int]$M1Port = 18091,
    [int]$WebPort = 18891,
    [string]$Model = 'qwen3:4b',
    [string]$Python = '',
    [int]$TaskTimeout = 240,
    [string]$OutFile = ''
)

$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
if ([string]::IsNullOrWhiteSpace($WorkDir)) {
    $WorkDir = Join-Path $repoRoot 'var\smoke-release'
} else {
    $WorkDir = [IO.Path]::GetFullPath($WorkDir)
}
$PackageZip = (Resolve-Path -LiteralPath $PackageZip).Path

function Test-Listening([int]$Port) {
    return [bool](Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
}

function Wait-Health([string]$Url, [int]$Seconds = 30) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        try {
            return Invoke-RestMethod -Uri $Url -TimeoutSec 2
        } catch {
            Start-Sleep -Milliseconds 500
        }
    }
    return $null
}

if (Test-Listening $M1Port) { throw "port $M1Port is already in use" }
if (Test-Listening $WebPort) { throw "port $WebPort is already in use" }
if (Test-Path -LiteralPath $WorkDir) { Remove-Item -LiteralPath $WorkDir -Recurse -Force }
New-Item -ItemType Directory -Force -Path $WorkDir | Out-Null

if ([string]::IsNullOrWhiteSpace($Python)) {
    $preferred = 'D:\develop\Python\python.exe'
    $Python = if (Test-Path -LiteralPath $preferred) {
        $preferred
    } else {
        (Get-Command python.exe -ErrorAction Stop).Source
    }
}

$startedAt = Get-Date
$m1 = $null
$web = $null
$task = $null
$webExited = $false
$m1Exited = $false
$failure = $null
$result = $null

try {
    Expand-Archive -LiteralPath $PackageZip -DestinationPath (Join-Path $WorkDir 'package')
    $pkg = Get-ChildItem -LiteralPath (Join-Path $WorkDir 'package') -Directory | Select-Object -First 1
    if (-not $pkg -or -not (Test-Path -LiteralPath (Join-Path $pkg.FullName 'm1.jar'))) {
        throw 'package does not contain m1.jar'
    }
    $srcZip = Join-Path $pkg.FullName 'bandi-src.zip'
    if (-not (Test-Path -LiteralPath $srcZip)) { throw 'package does not contain bandi-src.zip' }

    $app = Join-Path $WorkDir 'app'
    Expand-Archive -LiteralPath $srcZip -DestinationPath $app
    if (-not (Test-Path -LiteralPath (Join-Path $app 'v2\bandi\local_web.py'))) {
        throw 'source archive is missing v2/bandi/local_web.py'
    }
    $contracts = Join-Path $app 'vendor\m1-contract'
    if (-not (Test-Path -LiteralPath $contracts)) { throw 'source archive is missing vendor/m1-contract' }

    $data = Join-Path $WorkDir 'var'
    New-Item -ItemType Directory -Force -Path $data | Out-Null
    $token = [guid]::NewGuid().ToString('N')
    $env:BANDI_M1_TOKEN = $token
    $env:BANDI_ROOT = $app
    $env:BANDI_VAR = $data
    $env:BANDI_M1_URL = "http://127.0.0.1:$M1Port"
    $env:BANDI_M1_MODE = 'http'

    $m1Out = Join-Path $WorkDir 'm1.out.log'
    $m1Err = Join-Path $WorkDir 'm1.err.log'
    $m1 = Start-Process -FilePath 'java' -ArgumentList @(
        '-jar', (Join-Path $pkg.FullName 'm1.jar'),
        '--port', "$M1Port",
        '--data', $data,
        '--contracts', $contracts
    ) -WorkingDirectory $app -WindowStyle Hidden `
        -RedirectStandardOutput $m1Out -RedirectStandardError $m1Err -PassThru

    $m1Health = Wait-Health "http://127.0.0.1:$M1Port/health" 30
    if (-not $m1Health -or $m1Health.status -ne 'ok') {
        throw "M1 health check failed: $($m1Health | ConvertTo-Json -Compress); see $m1Err"
    }

    $webOut = Join-Path $WorkDir 'web.out.log'
    $webErr = Join-Path $WorkDir 'web.err.log'
    $web = Start-Process -FilePath $Python -ArgumentList @(
        '-m', 'bandi.local_web',
        '--port', "$WebPort",
        '--provider', 'ollama',
        '--model', $Model,
        '--base-url', 'http://127.0.0.1:11434/v1',
        '--m1-mode', 'http',
        '--max-turns', '10',
        '--exit-on-idle', '90',
        '--m1-pid', "$($m1.Id)"
    ) -WorkingDirectory (Join-Path $app 'v2') -WindowStyle Hidden `
        -RedirectStandardOutput $webOut -RedirectStandardError $webErr -PassThru

    $webHealth = Wait-Health "http://127.0.0.1:$WebPort/api/health" 30
    if (-not $webHealth) { throw "local Web health check failed; see $webErr" }

    $taskText = '读取 README.md 的前 80 行，然后列出项目名称和三个一级标题。'
    $payload = @{
        task = $taskText
        mode = 'task'
        write = $false
        dangerous = $false
    } | ConvertTo-Json -Compress
    $created = Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:$WebPort/api/tasks" `
        -ContentType 'application/json; charset=utf-8' `
        -Body ([Text.Encoding]::UTF8.GetBytes($payload)) -TimeoutSec 10
    $taskId = $created.id
    if ([string]::IsNullOrWhiteSpace($taskId)) { throw 'task submission returned no id' }

    $terminal = @('succeeded', 'failed', 'cancelled', 'outcome_unknown', 'degraded', 'error')
    $deadline = (Get-Date).AddSeconds($TaskTimeout)
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Seconds 3
        try {
            $task = Invoke-RestMethod -Uri "http://127.0.0.1:$WebPort/api/tasks/$taskId" -TimeoutSec 5
        } catch {
            $task = $null
            continue
        }
        if ($task -and $terminal -contains $task.status) { break }
    }
    if (-not $task) { throw 'task disappeared while polling' }
    if ($task.status -ne 'succeeded') {
        $failure = "task did not succeed: $($task.status)"
    }

    # 模拟关闭标签页：页面卸载 beacon 打到 leave；Web 应停止本次启动的 M1。
    Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:$WebPort/api/session/leave" `
        -ContentType 'application/json' -Body '{}' -TimeoutSec 5 | Out-Null

    $webDeadline = (Get-Date).AddSeconds(12)
    while ((Get-Date) -lt $webDeadline) {
        $web.Refresh()
        if ($web.HasExited) { $webExited = $true; break }
        Start-Sleep -Milliseconds 500
    }
    $m1Deadline = (Get-Date).AddSeconds(12)
    while ((Get-Date) -lt $m1Deadline) {
        $m1.Refresh()
        if ($m1.HasExited -or -not (Test-Listening $M1Port)) { $m1Exited = $true; break }
        Start-Sleep -Milliseconds 500
    }
    if (-not $webExited) { $failure = "$failure; web did not exit after leave".TrimStart('; ') }
    if (-not $m1Exited) { $failure = "$failure; M1 did not stop after web exit".TrimStart('; ') }

    $result = [pscustomobject]@{
        package = $PackageZip
        source_sha256 = (Get-FileHash -LiteralPath $srcZip -Algorithm SHA256).Hash
        task_id = $taskId
        run_id = $task.run_id
        task_status = $task.status
        answer = $task.result.content
        model = $Model
        m1_health = $m1Health.status
        web_health = $webHealth.status
        web_exited = $webExited
        m1_exited = $m1Exited
        elapsed_seconds = [math]::Round(((Get-Date) - $startedAt).TotalSeconds, 1)
        work_dir = $WorkDir
        logs = @{ m1_out = $m1Out; m1_err = $m1Err; web_out = $webOut; web_err = $webErr }
    }
} catch {
    $failure = $_.Exception.Message
} finally {
    if ($web -and -not $web.HasExited) { Stop-Process -Id $web.Id -Force -ErrorAction SilentlyContinue }
    if ($m1 -and -not $m1.HasExited) {
        $conn = Get-NetTCPConnection -LocalPort $M1Port -State Listen -ErrorAction SilentlyContinue
        if ($conn) { Stop-Process -Id $conn.OwningProcess -Force -ErrorAction SilentlyContinue }
        Stop-Process -Id $m1.Id -Force -ErrorAction SilentlyContinue
    }
}

if ($failure) {
    $failureResult = [pscustomobject]@{
        ok = $false
        error = $failure
        package = $PackageZip
        work_dir = $WorkDir
        task = $task
    }
    if (-not [string]::IsNullOrWhiteSpace($OutFile)) {
        $outPath = [IO.Path]::GetFullPath($OutFile)
        New-Item -ItemType Directory -Path (Split-Path -Parent $outPath) -Force | Out-Null
        $failureResult | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $outPath -Encoding UTF8
    }
    $failureResult | ConvertTo-Json -Depth 8 -Compress
    exit 1
}

if (-not [string]::IsNullOrWhiteSpace($OutFile)) {
    $outPath = [IO.Path]::GetFullPath($OutFile)
    New-Item -ItemType Directory -Path (Split-Path -Parent $outPath) -Force | Out-Null
    $result | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $outPath -Encoding UTF8
}
$result | ConvertTo-Json -Depth 8 -Compress
