param(
    [string]$OutputDir = "dist",
    [string]$PackageName = "",
    [switch]$IncludeRootFolder
)

$ErrorActionPreference = "Stop"
$script = Join-Path $PSScriptRoot "scripts\package-cyberagent.ps1"
$childArgs = @(
    "-NoProfile",
    "-ExecutionPolicy", "Bypass",
    "-File", $script,
    "-OutputDir", $OutputDir
)

if ($PackageName) { $childArgs += @("-PackageName", $PackageName) }
if ($IncludeRootFolder) { $childArgs += "-IncludeRootFolder" }

& powershell @childArgs
exit $LASTEXITCODE
