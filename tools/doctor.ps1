param(
    [string]$Root = '',
    [string]$M1Url = '',
    [switch]$Json,
    [string]$OutFile = ''
)

$ErrorActionPreference = 'Stop'
if ([string]::IsNullOrWhiteSpace($Root)) {
    $Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
} else {
    $Root = (Resolve-Path -LiteralPath $Root).Path
}
. (Join-Path $PSScriptRoot 'resolve-python.ps1')
$python = Resolve-BandiPython -Root $Root -RequireLark
if (-not $python) {
    Write-Host '未找到可用 Python：先创建 v2\.venv 并安装 v2\requirements.txt，或设置 BANDI_PYTHON。'
    exit 1
}
if ([string]::IsNullOrWhiteSpace($M1Url)) {
    $M1Url = 'http://127.0.0.1:18080'
}

$doctorArgs = @('-m', 'bandi.doctor', '--root', $Root, '--m1-url', $M1Url)
if ($Json) { $doctorArgs += '--json' }
if (-not [string]::IsNullOrWhiteSpace($OutFile)) { $doctorArgs += @('--out', $OutFile) }

Push-Location (Join-Path $Root 'v2')
try {
    & $python @doctorArgs
    $code = $LASTEXITCODE
} finally {
    Pop-Location
}
exit $code