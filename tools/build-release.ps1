param(
    [Parameter(Mandatory = $true)][string]$Version,
    [string]$Commit = 'HEAD',
    [string]$M1Jar = '',
    [string]$OutDir = '',
    [string]$ResultFile = '',
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
if ($Version -notmatch '^1\.0\.0-rc\.\d+$') {
    throw "Version must look like 1.0.0-rc.N, got: $Version"
}
if ([string]::IsNullOrWhiteSpace($OutDir)) {
    $OutDir = Join-Path $repoRoot 'var\releases'
}
$OutDir = (Resolve-Path -LiteralPath (New-Item -ItemType Directory -Force -Path $OutDir)).Path

$commitHash = (& git -C $repoRoot rev-parse "$Commit^{commit}").Trim()
if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($commitHash)) {
    throw "cannot resolve commit: $Commit"
}
$head = (& git -C $repoRoot rev-parse HEAD).Trim()
if ($commitHash -ne $head) {
    throw "only the current HEAD can be packaged; commit=$commitHash head=$head"
}
$dirty = @(& git -C $repoRoot status --porcelain)
if ($LASTEXITCODE -ne 0) { throw "git status failed" }
if ($dirty.Count -gt 0) {
    throw "working tree is dirty; commit or stash changes before packaging:`n$($dirty -join "`n")"
}

$tracked = @(& git -C $repoRoot -c core.quotePath=false ls-tree -r --name-only $commitHash)
if ($LASTEXITCODE -ne 0 -or $tracked.Count -eq 0) {
    throw "no tracked files found at $commitHash"
}

if ([string]::IsNullOrWhiteSpace($M1Jar)) {
    $releaseDirs = @(Get-ChildItem -LiteralPath $OutDir -Directory -Filter 'v1.0.0-rc.*' |
        Where-Object { $_.Name -match '^v1\.0\.0-rc\.\d+$' } |
        Sort-Object { [int](($_.Name -replace '^v1\.0\.0-rc\.', '')) } -Descending)
    foreach ($dir in $releaseDirs) {
        $candidate = Join-Path $dir.FullName 'm1.jar'
        if (Test-Path -LiteralPath $candidate) {
            $M1Jar = $candidate
            break
        }
    }
    if ([string]::IsNullOrWhiteSpace($M1Jar)) {
        throw "no previous m1.jar found under $OutDir; pass -M1Jar explicitly"
    }
}
$M1Jar = (Resolve-Path -LiteralPath $M1Jar).Path

$releaseDir = Join-Path $OutDir "v$Version"
if (Test-Path -LiteralPath $releaseDir) {
    if (-not $Force) {
        throw "release directory already exists: $releaseDir; pass -Force to replace it"
    }
    Remove-Item -LiteralPath $releaseDir -Recurse -Force
}
$stageSource = Join-Path $OutDir "_build-$Version-src"
$stageCandidate = Join-Path $OutDir "_build-$Version-cand"
foreach ($stage in @($stageSource, $stageCandidate)) {
    if (Test-Path -LiteralPath $stage) { Remove-Item -LiteralPath $stage -Recurse -Force }
}

try {
    New-Item -ItemType Directory -Path $stageSource -Force | Out-Null
    foreach ($rel in $tracked) {
        $sourcePath = Join-Path $repoRoot $rel
        if (-not (Test-Path -LiteralPath $sourcePath -PathType Leaf)) {
            throw "tracked file is missing from working tree: $rel"
        }
        $destPath = Join-Path $stageSource $rel
        $destDir = Split-Path -Parent $destPath
        if (-not (Test-Path -LiteralPath $destDir)) {
            New-Item -ItemType Directory -Path $destDir -Force | Out-Null
        }
        Copy-Item -LiteralPath $sourcePath -Destination $destPath -Force
    }

    New-Item -ItemType Directory -Path $releaseDir -Force | Out-Null
    Copy-Item -LiteralPath $M1Jar -Destination (Join-Path $releaseDir 'm1.jar') -Force

    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $srcZip = Join-Path $releaseDir 'bandi-src.zip'
    [IO.Compression.ZipFile]::CreateFromDirectory(
        $stageSource, $srcZip, [IO.Compression.CompressionLevel]::Optimal, $false)

    $candidateRoot = Join-Path $stageCandidate "v$Version"
    New-Item -ItemType Directory -Path $candidateRoot -Force | Out-Null
    Copy-Item -LiteralPath $srcZip -Destination (Join-Path $candidateRoot 'bandi-src.zip') -Force
    Copy-Item -LiteralPath (Join-Path $releaseDir 'm1.jar') -Destination (Join-Path $candidateRoot 'm1.jar') -Force
    $packageZip = Join-Path $OutDir "bandi-v$Version.zip"
    if (Test-Path -LiteralPath $packageZip) {
        if (-not $Force) {
            throw "package already exists: $packageZip; pass -Force to replace it"
        }
        Remove-Item -LiteralPath $packageZip -Force
    }
    [IO.Compression.ZipFile]::CreateFromDirectory(
        $stageCandidate, $packageZip, [IO.Compression.CompressionLevel]::Optimal, $false)

    function Get-Artifact([string]$Path) {
        $item = Get-Item -LiteralPath $Path
        return [ordered]@{
            bytes = $item.Length
            sha256 = (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash
        }
    }

    $result = [ordered]@{
        version = $Version
        head = $commitHash
        source_entries = $tracked.Count
        release_dir = $releaseDir
        package_zip = $packageZip
        artifacts = [ordered]@{
            'm1.jar' = Get-Artifact (Join-Path $releaseDir 'm1.jar')
            'bandi-src.zip' = Get-Artifact $srcZip
            "bandi-v$Version.zip" = Get-Artifact $packageZip
        }
    }
    if ([string]::IsNullOrWhiteSpace($ResultFile)) {
        $ResultFile = Join-Path $releaseDir 'build-result.json'
    } else {
        $ResultFile = [IO.Path]::GetFullPath($ResultFile)
        New-Item -ItemType Directory -Path (Split-Path -Parent $ResultFile) -Force | Out-Null
    }
    $result | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $ResultFile -Encoding UTF8
    $result | ConvertTo-Json -Depth 6
} finally {
    Remove-Item -LiteralPath $stageSource, $stageCandidate -Recurse -Force -ErrorAction SilentlyContinue
}
