# 统一的 Python 解释器解析：优先项目 venv，其次 BANDI_PYTHON，最后 PATH/已知安装位置。
# 用法：. (Join-Path $PSScriptRoot 'resolve-python.ps1')
#   $py = Resolve-BandiPython -Root $root [-RequireLark]

function Test-BandiPython {
    param(
        [Parameter(Mandatory = $true)][string]$Exe,
        [switch]$RequireLark
    )
    if (-not (Test-Path -LiteralPath $Exe)) { return $false }
    # 探针必须只用单引号：Windows PowerShell 5.1 在向原生 exe 传参时会把参数里的
    # 双引号剥掉，python 收到 find_spec(lark_oapi) 会抛 NameError 并返回 1，
    # 从而把装好依赖的 venv 误判为不可用。
    $probe = if ($RequireLark) {
        'import importlib.util,sys;sys.exit(0 if importlib.util.find_spec(''lark_oapi'') else 1)'
    } else {
        'import sys;sys.exit(0 if sys.version_info >= (3, 10) else 1)'
    }
    try {
        & $Exe -c $probe 2>$null | Out-Null
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    }
}

function Resolve-BandiPython {
    param(
        [Parameter(Mandatory = $true)][string]$Root,
        [switch]$RequireLark
    )
    $candidates = @()
    if (-not [string]::IsNullOrWhiteSpace($env:BANDI_PYTHON)) { $candidates += $env:BANDI_PYTHON }
    $candidates += (Join-Path $Root 'v2\.venv\Scripts\python.exe')
    $cmd = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($cmd) { $candidates += $cmd.Source }
    $candidates += 'D:\develop\Python\python.exe'
    foreach ($candidate in ($candidates | Where-Object { $_ } | Select-Object -Unique)) {
        if (Test-BandiPython -Exe $candidate -RequireLark:$RequireLark) { return $candidate }
    }
    return $null
}