param(
    [Parameter(Mandatory = $true)][string]$Destination,
    [string]$Source = (Join-Path (Split-Path -Parent $PSScriptRoot) "var")
)
$ErrorActionPreference = "Stop"
if (-not (Test-Path -LiteralPath $Source)) { throw "source not found: $Source" }
$repoRoot = Split-Path -Parent $PSScriptRoot
$Source = (Resolve-Path -LiteralPath $Source).Path
$Destination = [IO.Path]::GetFullPath($Destination)
New-Item -ItemType Directory -Force -Path $Destination | Out-Null
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$staging = Join-Path $Destination ".staging-$stamp"
$zip = Join-Path $Destination "bandi-var-$stamp.zip"
New-Item -ItemType Directory -Force -Path $staging | Out-Null
try {
    # SQLite 用 backup API；直接压缩 live .db/-wal 可能得到不一致快照。
    Push-Location (Join-Path $repoRoot "v2")
    try {
        & python -m bandi.ops_backup --source $Source --destination $staging
        if ($LASTEXITCODE -ne 0) { throw "ops_backup failed with exit $LASTEXITCODE" }
    } finally {
        Pop-Location
    }
    Compress-Archive -Path (Join-Path $staging "*") -DestinationPath $zip -Force
} finally {
    Remove-Item -LiteralPath $staging -Recurse -Force -ErrorAction SilentlyContinue
}
Write-Output $zip
