param(
    [Alias('v')]
    [switch]$Version,
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$MavenArgs
)

$ErrorActionPreference = 'Stop'
if ($Version) {
    $MavenArgs = @('-v') + $MavenArgs
}
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$mvn = Join-Path $root 'tools\apache-maven-3.9.9\bin\mvn.cmd'

if (-not (Test-Path -LiteralPath $mvn)) {
    throw "Maven not found at $mvn; set BANDI_MVN or restore tools/apache-maven-3.9.9."
}

if (-not $env:JAVA_HOME) {
    $java = Get-Command java -ErrorAction SilentlyContinue
    if ($java) {
        $env:JAVA_HOME = Split-Path (Split-Path $java.Source -Parent) -Parent
    }
}

& $mvn @MavenArgs
exit $LASTEXITCODE
