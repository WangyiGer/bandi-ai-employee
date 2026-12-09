param(
    [int]$Port = 18080,
    [string]$Data = 'var\m1'
)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$jar = Join-Path $root 'm1\target\m1.jar'
$contracts = Join-Path $root 'vendor\m1-contract'
$dataPath = Join-Path $root $Data

if (-not $env:BANDI_M1_TOKEN) {
    $env:BANDI_M1_TOKEN = [guid]::NewGuid().ToString('N')
    Write-Host 'BANDI_M1_TOKEN was empty; generated a per-process token for this dev M1.'
}

if (-not (Test-Path -LiteralPath $jar)) {
    & (Join-Path $root 'tools\mvn.ps1') -f (Join-Path $root 'm1\pom.xml') -B -DskipTests package
    if ($LASTEXITCODE -ne 0) { throw 'm1 package failed' }
}

Write-Host "M1: http://127.0.0.1:$Port  data=$dataPath"
& java -jar $jar --port $Port --data $dataPath --contracts $contracts
