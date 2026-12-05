param(
    [string]$BaseUrl = "http://127.0.0.1:18080",
    [int]$TimeoutSec = 5
)
$ErrorActionPreference = "Stop"
try {
    $health = Invoke-RestMethod -Uri "$BaseUrl/health" -TimeoutSec $TimeoutSec -Method Get
    if ($health.status -ne "ok") { throw "unexpected health status: $($health.status)" }
    Write-Output ("OK " + ($health | ConvertTo-Json -Compress))
    exit 0
} catch {
    Write-Error ("healthcheck failed: " + $_.Exception.Message)
    exit 1
}
