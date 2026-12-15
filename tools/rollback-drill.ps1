param(
    [string]$CandidateZip = '',
    [string]$PreviousZip = '',
    [string]$SourceDb = '',
    [string]$RunId = '',
    [int]$Port = 18095,
    [string]$OutDir = '',
    [string]$OutFile = ''
)
$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
if ([string]::IsNullOrWhiteSpace($SourceDb)) {
    $SourceDb = Join-Path $repoRoot 'var\m1\m1.db'
}
if ([string]::IsNullOrWhiteSpace($OutDir)) {
    $OutDir = Join-Path $repoRoot 'var\rollback-drill'
}

# 默认取 var/releases 中 rc 编号最大的两个候选包，避免脚本写死旧版本。
function Get-LatestReleaseZips {
    $releaseRoot = Join-Path $repoRoot 'var\releases'
    return @(Get-ChildItem -LiteralPath $releaseRoot -File -Filter 'bandi-v1.0.0-rc.*.zip' -ErrorAction Stop |
        Where-Object { $_.BaseName -match '^bandi-v1\.0\.0-rc\.\d+$' } |
        Sort-Object { [int](($_.BaseName -replace 'bandi-v1\.0\.0-rc\.', '')) } -Descending)
}

$zips = $null
if ([string]::IsNullOrWhiteSpace($CandidateZip) -or [string]::IsNullOrWhiteSpace($PreviousZip)) {
    $zips = Get-LatestReleaseZips
    if ($zips.Count -lt 2) { throw "need at least two bandi-v1.0.0-rc.*.zip packages under var\releases" }
}
if ([string]::IsNullOrWhiteSpace($CandidateZip)) {
    $CandidateZip = $zips[0].FullName
}
if ([string]::IsNullOrWhiteSpace($PreviousZip)) {
    $candidatePath = (Resolve-Path -LiteralPath $CandidateZip).Path
    $previous = $zips | Where-Object { $_.FullName -ne $candidatePath } | Select-Object -First 1
    if (-not $previous) { throw "previous package not found next to candidate: $CandidateZip" }
    $PreviousZip = $previous.FullName
}

$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$work = Join-Path $OutDir "run-$stamp"
$dataDir = Join-Path $work 'data'
$resultPath = Join-Path $work 'result.json'
$python = (Get-Command python.exe -ErrorAction Stop).Source
$java = (Get-Command java.exe -ErrorAction Stop).Source

function Assert-NoListener([int]$Port) {
    $listener = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
    if ($listener) { throw "port $Port is already in use by pid $($listener.OwningProcess)" }
}

function Get-PackageJar([string]$ZipPath, [string]$Name) {
    $dest = Join-Path $work $Name
    Expand-Archive -LiteralPath $ZipPath -DestinationPath $dest -Force
    $jar = Get-ChildItem -LiteralPath $dest -Recurse -File -Filter 'm1.jar' | Select-Object -First 1
    if (-not $jar) { throw "package does not contain m1.jar: $ZipPath" }
    $srcZip = Get-ChildItem -LiteralPath $dest -Recurse -File -Filter 'bandi-src.zip' | Select-Object -First 1
    if (-not $srcZip) { throw "package does not contain bandi-src.zip: $ZipPath" }
    $srcDir = Join-Path $dest 'src'
    Expand-Archive -LiteralPath $srcZip.FullName -DestinationPath $srcDir -Force
    $contracts = Get-ChildItem -LiteralPath $srcDir -Recurse -Directory -Filter 'm1-contract' | Select-Object -First 1
    if (-not $contracts) { throw "source package does not contain vendor/m1-contract: $ZipPath" }
    return [pscustomobject]@{ jar = $jar.FullName; contracts = $contracts.FullName }
}

function Wait-M1([int]$Port, [int]$Seconds = 30) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        try {
            $health = Invoke-RestMethod "http://127.0.0.1:$Port/health" -TimeoutSec 2
            if ($health.status -eq 'ok') { return $health }
        } catch {
        }
        Start-Sleep -Milliseconds 400
    }
    throw "M1 health check timed out on port $Port"
}

function Stop-M1([int]$Port, $Process) {
    $conn = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
    if ($conn) { Stop-Process -Id $conn.OwningProcess -Force -ErrorAction SilentlyContinue }
    if ($Process -and -not $Process.HasExited) { Stop-Process -Id $Process.Id -Force -ErrorAction SilentlyContinue }
    Start-Sleep -Milliseconds 500
}

function Invoke-RunAudit([string]$BaseUrl, [string]$RunId, [string]$Token) {
    return Invoke-RestMethod "$BaseUrl/runs/$RunId/audit" -Headers @{ Authorization = "Bearer $Token" } -TimeoutSec 10
}

function Invoke-RunView([string]$BaseUrl, [string]$RunId, [string]$Token) {
    return Invoke-RestMethod "$BaseUrl/runs/$RunId" -Headers @{ Authorization = "Bearer $Token" } -TimeoutSec 10
}

function Start-M1([string]$Jar, [string]$Contracts, [string]$Data, [int]$Port, [string]$LogPrefix) {
    $outLog = Join-Path $work "$LogPrefix.out.log"
    $errLog = Join-Path $work "$LogPrefix.err.log"
    $process = Start-Process -FilePath $java -ArgumentList @(
        '-jar', $Jar, '--port', "$Port", '--data', $Data, '--contracts', $Contracts
    ) -WorkingDirectory $repoRoot -WindowStyle Hidden -PassThru -RedirectStandardOutput $outLog -RedirectStandardError $errLog
    try {
        $health = Wait-M1 $Port
        return [pscustomobject]@{ process = $process; health = $health; stdout = $outLog; stderr = $errLog }
    } catch {
        if ($process -and -not $process.HasExited) { Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue }
        $tail = if (Test-Path -LiteralPath $errLog) { (Get-Content -LiteralPath $errLog -Tail 20) -join ' | ' } else { '' }
        throw "$($_.Exception.Message); stderr=$tail"
    }
}

New-Item -ItemType Directory -Force -Path $dataDir | Out-Null
Assert-NoListener $Port
$token = [guid]::NewGuid().ToString('N')
$env:BANDI_M1_TOKEN = $token

# SQLite backup API 复制出一致快照，避免直接复制 live db/wal。
$backupScript = Join-Path $work 'backup_db.py'
@'
import sqlite3, sys
src = sqlite3.connect(sys.argv[1])
dst = sqlite3.connect(sys.argv[2])
src.backup(dst)
dst.close()
src.close()
'@ | Set-Content -LiteralPath $backupScript -Encoding UTF8
$drillDb = Join-Path $dataDir 'm1.db'
& $python $backupScript $SourceDb $drillDb
if ($LASTEXITCODE -ne 0) { throw "sqlite backup failed with exit $LASTEXITCODE" }

if ([string]::IsNullOrWhiteSpace($RunId)) {
    $pickScript = Join-Path $work 'pick_run.py'
    @'
import sqlite3, sys
db = sqlite3.connect(sys.argv[1])
row = db.execute("select run_id from run_events group by run_id order by count(*) desc limit 1").fetchone()
if not row:
    row = db.execute("select run_id from runs order by rowid desc limit 1").fetchone()
print(row[0] if row else "")
'@ | Set-Content -LiteralPath $pickScript -Encoding UTF8
    $RunId = (& $python $pickScript $drillDb).Trim()
}
if ([string]::IsNullOrWhiteSpace($RunId)) { throw "no run found in $SourceDb" }

try {
    $candidate = Get-PackageJar $CandidateZip 'candidate'
    $previous = Get-PackageJar $PreviousZip 'previous'

    $candidateProcess = Start-M1 $candidate.jar $candidate.contracts $dataDir $Port 'candidate'
    $candidateHealth = $candidateProcess.health
    $candidateAudit = Invoke-RunAudit "http://127.0.0.1:$Port" $RunId $token
    $candidateRun = Invoke-RunView "http://127.0.0.1:$Port" $RunId $token
    Stop-M1 $Port $candidateProcess.process

    $previousProcess = Start-M1 $previous.jar $previous.contracts $dataDir $Port 'previous'
    $previousHealth = $previousProcess.health
    $previousAudit = Invoke-RunAudit "http://127.0.0.1:$Port" $RunId $token
    $previousRun = Invoke-RunView "http://127.0.0.1:$Port" $RunId $token
    Stop-M1 $Port $previousProcess.process

    $candidateEvents = @($candidateAudit.items).Count
    $previousEvents = @($previousAudit.items).Count
    if (-not $candidateAudit.ok -or -not $previousAudit.ok) { throw "audit chain check failed" }
    if ($candidateEvents -ne $previousEvents) {
        throw "audit event count changed after rollback: $candidateEvents -> $previousEvents"
    }
    if ($candidateRun.status -ne $previousRun.status) {
        throw "run status changed after rollback: $($candidateRun.status) -> $($previousRun.status)"
    }
    if ($candidateHealth.contract_version -ne $previousHealth.contract_version) {
        throw "contract version changed after rollback: $($candidateHealth.contract_version) -> $($previousHealth.contract_version)"
    }

    [pscustomobject]@{
        ok = $true
        generated_at = (Get-Date).ToString('o')
        run_id = $RunId
        candidate = [pscustomobject]@{
            zip = (Resolve-Path -LiteralPath $CandidateZip).Path
            status = $candidateHealth.status
            contract_version = $candidateHealth.contract_version
            run_status = $candidateRun.status
            audit_ok = $candidateAudit.ok
            first_bad_seq = $candidateAudit.first_bad_seq
            audit_events = $candidateEvents
        }
        previous = [pscustomobject]@{
            zip = (Resolve-Path -LiteralPath $PreviousZip).Path
            status = $previousHealth.status
            contract_version = $previousHealth.contract_version
            run_status = $previousRun.status
            audit_ok = $previousAudit.ok
            first_bad_seq = $previousAudit.first_bad_seq
            audit_events = $previousEvents
        }
        data = [pscustomobject]@{
            source_db = (Resolve-Path -LiteralPath $SourceDb).Path
            drill_db = $drillDb
            bytes = (Get-Item -LiteralPath $drillDb).Length
        }
    } | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $resultPath -Encoding UTF8
    if (-not [string]::IsNullOrWhiteSpace($OutFile)) {
        $outPath = [IO.Path]::GetFullPath($OutFile)
        New-Item -ItemType Directory -Path (Split-Path -Parent $outPath) -Force | Out-Null
        Copy-Item -LiteralPath $resultPath -Destination $outPath -Force
    }
    Get-Content -LiteralPath $resultPath -Raw
} finally {
    Stop-M1 $Port $null
    Remove-Item Env:\BANDI_M1_TOKEN -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath (Join-Path $work 'candidate') -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath (Join-Path $work 'previous') -Recurse -Force -ErrorAction SilentlyContinue
}
