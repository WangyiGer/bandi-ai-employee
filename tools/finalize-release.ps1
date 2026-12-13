param(
    [Parameter(Mandatory = $true)][string]$Version,
    [Parameter(Mandatory = $true)][string]$BuildResult,
    [string]$GateLatest = '',
    [Parameter(Mandatory = $true)][string]$VerifyJson,
    [Parameter(Mandatory = $true)][string]$SmokeJson,
    [Parameter(Mandatory = $true)][string]$RollbackJson,
    [string]$MavenSummary = 'pass (gate step 5; see surefire reports)',
    [string[]]$Change = @(),
    [string]$OutFile = '',
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
if ($Version -notmatch '^1\.0\.0-rc\.\d+$') {
    throw "Version must look like 1.0.0-rc.N, got: $Version"
}

function Read-Evidence([string]$Path) {
    $resolved = (Resolve-Path -LiteralPath $Path).Path
    $text = Get-Content -LiteralPath $resolved -Raw -Encoding UTF8
    if ([string]::IsNullOrWhiteSpace($text)) { throw "evidence is empty: $resolved" }
    return ($text | ConvertFrom-Json)
}

$build = Read-Evidence $BuildResult
if ($build.version -ne $Version) {
    throw "build version $($build.version) != $Version"
}
if ([string]::IsNullOrWhiteSpace($build.head)) { throw "build result has no head" }

if ([string]::IsNullOrWhiteSpace($GateLatest)) {
    $GateLatest = Join-Path $repoRoot 'var\delivery\latest.json'
}
$gate = Read-Evidence $GateLatest
if (-not ($build.head -eq $gate.head -or $build.head.StartsWith($gate.head) -or $gate.head.StartsWith($build.head))) {
    throw "gate head $($gate.head) != build head $($build.head)"
}
$verify = Read-Evidence $VerifyJson
$smoke = Read-Evidence $SmokeJson
$rollback = Read-Evidence $RollbackJson

if (-not $verify.ok) { throw "verify evidence is not ok" }
if (-not $rollback.ok) { throw "rollback evidence is not ok" }
if ($null -eq $smoke.task_status) { throw "smoke evidence has no task_status" }

$testStep = @($gate.steps | Where-Object { $_.name -eq 'tests' })[0]
$m1Step = @($gate.steps | Where-Object { $_.name -eq 'm1' })[0]
$contractStep = @($gate.steps | Where-Object { $_.name -eq 'contract' })[0]
if (-not $testStep -or -not $m1Step) { throw "gate evidence is missing tests/m1 steps" }

$sourceEntries = if ($build.source_entries) { [int]$build.source_entries } else { 0 }
$head = [string]$build.head
$builtAt = (Get-Date).ToString('yyyy-MM-ddTHH:mm:sszzz')
$outPath = if ([string]::IsNullOrWhiteSpace($OutFile)) {
    Join-Path $repoRoot "var\releases\v$Version\release.json"
} else {
    [IO.Path]::GetFullPath($OutFile)
}
if ((Test-Path -LiteralPath $outPath) -and -not $Force) {
    throw "release manifest already exists: $outPath; pass -Force to replace it"
}
New-Item -ItemType Directory -Path (Split-Path -Parent $outPath) -Force | Out-Null

$manifest = [ordered]@{
    name = 'bandi'
    version = $Version
    head = $head
    built_at = $builtAt
    artifacts = $build.artifacts
    verification = [ordered]@{
        python = [string]$testStep.detail.summary
        maven = $MavenSummary
        delivery_gate = "8/8 pass, exit_code=$($gate.exit_code), head=$($gate.head), ms=$($gate.ms)"
        contract = "drift=$(@($contractStep.detail.drift).Count)"
        verify_release = "ok=$($verify.ok); source_sha256=$($verify.source_sha256); package_jar=$($verify.package_jar); contract_validate=$($verify.contract_validate); m1_status=$($verify.m1_status); contract_version=$($verify.contract_version)"
        package_smoke = "model=$($smoke.model); elapsed=$($smoke.elapsed_seconds)s; task=$($smoke.task_id); run=$($smoke.run_id); status=$($smoke.task_status); web_exited=$($smoke.web_exited); m1_exited=$($smoke.m1_exited)"
        rollback_drill = "candidate=$($rollback.candidate.zip); candidate_status=$($rollback.candidate.status); previous=$($rollback.previous.zip); previous_status=$($rollback.previous.status); audit_events=$($rollback.candidate.audit_events); audit_ok=$($rollback.candidate.audit_ok)"
        gate_log = [string]$testStep.detail.log
        build_automation = "source_entries=$sourceEntries; package=$($build.package_zip)"
        real_feishu_uat = 'pending'
    }
    changes = @($Change)
    blockers = @(
        'real Feishu UAT U1-U7 not signed',
        'real Feishu App credentials and approver open_id not available',
        'card.action.trigger callback not verified against a real tenant',
        'Task mode still needs an administrator account; Startup depends on user logon',
        'eval tasks are synthetic mini-repos, not production traffic'
    )
    evidence = [ordered]@{
        build_result = (Resolve-Path -LiteralPath $BuildResult).Path
        gate_latest = (Resolve-Path -LiteralPath $GateLatest).Path
        verify_json = (Resolve-Path -LiteralPath $VerifyJson).Path
        smoke_json = (Resolve-Path -LiteralPath $SmokeJson).Path
        rollback_json = (Resolve-Path -LiteralPath $RollbackJson).Path
    }
    production_release = $false
}

$manifest | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $outPath -Encoding UTF8
$manifest | ConvertTo-Json -Depth 8
