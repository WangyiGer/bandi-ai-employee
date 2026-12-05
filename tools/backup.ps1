param(
    [Parameter(Mandatory = $true)][string]$Destination,
    [string]$Source = (Join-Path (Split-Path -Parent $PSScriptRoot) "var")
)
$ErrorActionPreference = "Stop"
if (-not (Test-Path -LiteralPath $Source)) { throw "source not found: $Source" }
New-Item -ItemType Directory -Force -Path $Destination | Out-Null
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$zip = Join-Path $Destination "bandi-var-$stamp.zip"
# SQLite WAL 一致性：先停服务再备份；在线备份请使用 sqlite3 .backup。
Compress-Archive -Path (Join-Path $Source "*") -DestinationPath $zip -Force
Write-Output $zip
