# 统一解析 M1 jar：开发目录、候选包根目录、源码包上级目录与 var/releases 自动回退。
# 只做只读路径探测；找不到时抛错，不启动任何进程。

function Resolve-BandiM1Jar {
    param(
        [Parameter(Mandatory = $true)][string]$Root
    )

    $candidates = [System.Collections.Generic.List[string]]::new()
    if (-not [string]::IsNullOrWhiteSpace($env:BANDI_M1_JAR)) {
        $candidates.Add($env:BANDI_M1_JAR)
    }
    # 候选包根目录、源码包根目录的上一级（package/v1.0.0-rc.x/bandi-src）
    $candidates.Add((Join-Path $Root 'm1.jar'))
    $candidates.Add((Join-Path (Split-Path -Parent $Root) 'm1.jar'))
    # 开发机 Maven 输出
    $candidates.Add((Join-Path $Root 'm1\target\m1.jar'))

    # var/releases/v1.0.0-rc.N/m1.jar，按 N 数值倒序，避免 rc.6 排在 rc.17 前面。
    $releaseRoot = Join-Path $Root 'var\releases'
    if (Test-Path -LiteralPath $releaseRoot) {
        $releaseDirs = Get-ChildItem -LiteralPath $releaseRoot -Directory -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -match '^v1\.0\.0-rc\.\d+$' } |
            Sort-Object { [int](($_.Name -replace '^v1\.0\.0-rc\.', '')) } -Descending
        foreach ($dir in $releaseDirs) {
            $candidates.Add((Join-Path $dir.FullName 'm1.jar'))
        }
    }

    foreach ($candidate in $candidates) {
        if (-not [string]::IsNullOrWhiteSpace($candidate) -and (Test-Path -LiteralPath $candidate -PathType Leaf)) {
            return (Resolve-Path -LiteralPath $candidate).Path
        }
    }
    throw "M1 jar not found. Looked for `$env:BANDI_M1_JAR, m1.jar, m1\target\m1.jar and var\releases\v1.0.0-rc.*\m1.jar under $Root"
}
