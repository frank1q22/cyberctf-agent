param(
    [string]$OutputDir = "dist",
    [string]$PackageName = "",
    [switch]$IncludeRootFolder
)

$ErrorActionPreference = "Stop"

$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).ProviderPath
Set-Location $Root

if (-not $PackageName) {
    $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
    $PackageName = "CyberCTF-Agent-$stamp.zip"
}

$outputRoot = Join-Path $Root $OutputDir
New-Item -ItemType Directory -Force -Path $outputRoot | Out-Null
$archivePath = Join-Path $outputRoot $PackageName
if (Test-Path $archivePath) {
    Remove-Item -LiteralPath $archivePath -Force
}

$staging = Join-Path ([System.IO.Path]::GetTempPath()) ("cyberctf-agent-package-" + [guid]::NewGuid().ToString("N"))
$rootName = "CyberCTF-Agent"
$stagingRoot = if ($IncludeRootFolder) { Join-Path $staging $rootName } else { $staging }
New-Item -ItemType Directory -Force -Path $stagingRoot | Out-Null

$excludeDirs = @(
    ".git",
    ".github\workflows\__pycache__",
    ".venv",
    "frank1q22\.venv",
    ".cyberagent",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".playwright-cli",
    ".vscode",
    ".idea",
    "logs",
    "datas",
    "data",
    "runs",
    "dist",
    "bin",
    "tools",
    "wordlists",
    "__pycache__"
)

$excludeFileNames = @(
    ".env",
    ".DS_Store",
    "Thumbs.db"
)

$excludeExtensions = @(
    ".pyc",
    ".pyo",
    ".db",
    ".sqlite",
    ".sqlite3",
    ".log"
)

function Test-IsExcluded {
    param([System.IO.FileSystemInfo]$Item)
    $relative = Get-RelativePathCompat -BasePath $Root -TargetPath $Item.FullName
    foreach ($dir in $excludeDirs) {
        if ($relative -eq $dir -or $relative.StartsWith("$dir\")) {
            return $true
        }
        if ($relative.Split("\") -contains $dir) {
            return $true
        }
    }
    if (-not $Item.PSIsContainer) {
        if ($excludeFileNames -contains $Item.Name) {
            return $true
        }
        if ($excludeExtensions -contains $Item.Extension.ToLowerInvariant()) {
            return $true
        }
        if ($Item.Name -like "*.bak*") {
            return $true
        }
    }
    return $false
}

function Get-RelativePathCompat {
    param(
        [string]$BasePath,
        [string]$TargetPath
    )
    $baseFull = (Resolve-Path -LiteralPath $BasePath).ProviderPath.TrimEnd("\") + "\"
    $targetFull = (Resolve-Path -LiteralPath $TargetPath).ProviderPath
    $baseUri = [Uri]$baseFull
    $targetUri = [Uri]$targetFull
    return [Uri]::UnescapeDataString($baseUri.MakeRelativeUri($targetUri).ToString()).Replace("/", "\")
}

try {
    $files = Get-ChildItem -LiteralPath $Root -Force -Recurse -File |
        Where-Object { -not (Test-IsExcluded $_) }

    foreach ($file in $files) {
        $relative = Get-RelativePathCompat -BasePath $Root -TargetPath $file.FullName
        $target = Join-Path $stagingRoot $relative
        $targetDir = Split-Path -Parent $target
        New-Item -ItemType Directory -Force -Path $targetDir | Out-Null
        Copy-Item -LiteralPath $file.FullName -Destination $target -Force
    }

    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [System.IO.Compression.ZipFile]::CreateFromDirectory($staging, $archivePath, [System.IO.Compression.CompressionLevel]::Optimal, $false)

    $archiveItem = Get-Item -LiteralPath $archivePath
    Write-Host "[+] Package created: $($archiveItem.FullName)"
    Write-Host "[+] Size: $([math]::Round($archiveItem.Length / 1MB, 2)) MB"
    Write-Host "[+] Files: $($files.Count)"
    Write-Host ""
    Write-Host "Share this zip. The receiver can install with:"
    Write-Host "  powershell -ExecutionPolicy Bypass -File .\install.ps1 -InstallPrerequisites"
} finally {
    if (Test-Path $staging) {
        Remove-Item -LiteralPath $staging -Recurse -Force
    }
}
