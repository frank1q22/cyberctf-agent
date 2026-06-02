param(
    [switch]$InstallPrerequisites,
    [switch]$BuildWorkerImage,
    [switch]$SkipWorkerImage,
    [switch]$Start,
    [string]$Mode = "docker",
    [int]$Port = 8000,
    [string]$OpenAIBaseUrl = "",
    [string]$OpenAIApiKey = "",
    [string]$LLMModel = "",
    [string]$WorkerType = "claudecode",
    [string]$AnthropicBaseUrl = "",
    [string]$WorkerImage = "cyberagent-ctf-worker:latest"
)

$ErrorActionPreference = "Stop"

if ($Mode -notin @("docker", "local")) {
    throw "Mode must be docker or local."
}
if ($WorkerType -notin @("claudecode", "codex", "pi", "mock")) {
    throw "WorkerType must be claudecode, codex, pi, or mock."
}

$Root = Resolve-Path (Join-Path $PSScriptRoot "..")
Set-Location $Root

function Test-CommandExists {
    param([string]$Name)
    return [bool](Get-Command $Name -ErrorAction SilentlyContinue)
}

function Invoke-NativeQuiet {
    param(
        [string]$FilePath,
        [string[]]$Arguments = @()
    )
    $oldErrorActionPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = "Continue"
        & $FilePath @Arguments *> $null
        return $LASTEXITCODE
    } catch {
        return 1
    } finally {
        $ErrorActionPreference = $oldErrorActionPreference
    }
}

function Update-ProcessPath {
    $machine = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $user = [Environment]::GetEnvironmentVariable("Path", "User")
    $env:Path = @($machine, $user, $env:Path) -join ";"
}

function Invoke-WingetInstall {
    param(
        [string]$Id,
        [string]$Name
    )
    if (-not (Test-CommandExists winget)) {
        throw "winget is not available. Install $Name manually, then rerun this script."
    }
    Write-Host "[*] Installing $Name with winget..."
    winget install --id $Id --exact --accept-source-agreements --accept-package-agreements
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to install $Name with winget."
    }
    Update-ProcessPath
}

function Ensure-Uv {
    if (Test-CommandExists uv) {
        Write-Host "[+] uv found: $((Get-Command uv).Source)"
        return
    }
    if (-not $InstallPrerequisites) {
        throw @"
uv is not installed.

Run this installer with -InstallPrerequisites, or install uv manually:
  powershell -ExecutionPolicy Bypass -File .\install.ps1 -InstallPrerequisites
"@
    }
    Write-Host "[*] Installing uv..."
    powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex"
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to install uv."
    }
    Update-ProcessPath
    if (-not (Test-CommandExists uv)) {
        throw "uv install finished, but uv is still not on PATH. Open a new PowerShell window and rerun."
    }
}

function Start-DockerDesktop {
    $dockerDesktop = Join-Path $env:ProgramFiles "Docker\Docker\Docker Desktop.exe"
    if (-not (Test-Path $dockerDesktop)) {
        return $false
    }
    $running = Get-Process -ErrorAction SilentlyContinue |
        Where-Object { $_.ProcessName -eq "Docker Desktop" } |
        Select-Object -First 1
    if (-not $running) {
        Write-Host "[*] Starting Docker Desktop..."
        Start-Process -FilePath $dockerDesktop -WindowStyle Hidden
    }
    return $true
}

function Test-DockerDaemon {
    return (Invoke-NativeQuiet -FilePath "docker" -Arguments @("info")) -eq 0
}

function Ensure-Docker {
    if ($Mode -ne "docker") {
        return
    }
    if (-not (Test-CommandExists docker)) {
        if (-not $InstallPrerequisites) {
            throw @"
Docker is not installed.

Run this installer with -InstallPrerequisites, or install Docker Desktop manually:
  powershell -ExecutionPolicy Bypass -File .\install.ps1 -InstallPrerequisites
"@
        }
        Invoke-WingetInstall -Id "Docker.DockerDesktop" -Name "Docker Desktop"
    }

    if (Test-DockerDaemon) {
        Write-Host "[+] Docker daemon is ready."
        return
    }

    $started = Start-DockerDesktop
    if ($started) {
        for ($i = 0; $i -lt 120; $i++) {
            Start-Sleep -Seconds 1
            if (Test-DockerDaemon) {
                Write-Host "[+] Docker daemon is ready."
                return
            }
        }
    }

    throw @"
Docker is installed, but the daemon is not ready.

Open Docker Desktop and wait until the engine is running, then rerun:
  powershell -ExecutionPolicy Bypass -File .\install.ps1
"@
}

function Set-EnvLine {
    param(
        [string[]]$Lines,
        [string]$Name,
        [string]$Value
    )
    $escaped = [regex]::Escape($Name)
    $line = "$Name=$Value"
    $found = $false
    $updated = foreach ($item in $Lines) {
        if ($item -match "^\s*#?\s*$escaped\s*=") {
            $found = $true
            $line
        } else {
            $item
        }
    }
    if (-not $found) {
        $updated += $line
    }
    return $updated
}

function Derive-AnthropicBaseUrl {
    param([string]$BaseUrl)
    if (-not $BaseUrl) {
        return ""
    }
    return ($BaseUrl.TrimEnd("/") -replace "/v1$", "")
}

function Ensure-DotEnv {
    $envPath = Join-Path $Root ".env"
    $examplePath = Join-Path $Root ".env.example"
    if (-not (Test-Path $envPath)) {
        if (-not (Test-Path $examplePath)) {
            throw ".env.example is missing."
        }
        Copy-Item -LiteralPath $examplePath -Destination $envPath
        Write-Host "[+] Created .env from .env.example"
    }

    $lines = @(Get-Content -Encoding UTF8 $envPath)
    $lines = Set-EnvLine -Lines $lines -Name "CYBERAGENT_EXECUTION_MODE" -Value $Mode
    $lines = Set-EnvLine -Lines $lines -Name "CYBERAGENT_WORKER_TYPE" -Value $WorkerType
    $lines = Set-EnvLine -Lines $lines -Name "CYBERAGENT_WORKER_IMAGE" -Value $WorkerImage

    if ($OpenAIBaseUrl) {
        $lines = Set-EnvLine -Lines $lines -Name "OPENAI_BASE_URL" -Value $OpenAIBaseUrl
    }
    if ($OpenAIApiKey) {
        $lines = Set-EnvLine -Lines $lines -Name "OPENAI_API_KEY" -Value $OpenAIApiKey
    }
    if ($LLMModel) {
        $lines = Set-EnvLine -Lines $lines -Name "LLM_MODEL" -Value $LLMModel
    }
    if ($WorkerType -eq "claudecode") {
        $derivedAnthropicBase = if ($AnthropicBaseUrl) { $AnthropicBaseUrl } else { Derive-AnthropicBaseUrl $OpenAIBaseUrl }
        if ($derivedAnthropicBase) {
            $lines = Set-EnvLine -Lines $lines -Name "ANTHROPIC_BASE_URL" -Value $derivedAnthropicBase
        }
        $lines = Set-EnvLine -Lines $lines -Name "ANTHROPIC_AUTH_TOKEN" -Value '${OPENAI_API_KEY}'
        $lines = Set-EnvLine -Lines $lines -Name "ANTHROPIC_API_KEY" -Value '${OPENAI_API_KEY}'
    }

    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllLines($envPath, $lines, $utf8NoBom)
    Write-Host "[+] .env is ready."
}

function Test-DockerImage {
    param([string]$Image)
    return (Invoke-NativeQuiet -FilePath "docker" -Arguments @("image", "inspect", $Image)) -eq 0
}

function Ensure-WorkerImage {
    if ($Mode -ne "docker" -or $SkipWorkerImage) {
        return
    }
    if (Test-DockerImage $WorkerImage) {
        Write-Host "[+] Docker worker image exists: $WorkerImage"
        return
    }
    if (-not $BuildWorkerImage) {
        if ($Start) {
            throw @"
Docker worker image is missing: $WorkerImage

Build it before starting:
  powershell -ExecutionPolicy Bypass -File .\install.ps1 -BuildWorkerImage -Start

Or install first without starting:
  powershell -ExecutionPolicy Bypass -File .\install.ps1
"@
        }
        Write-Warning "Docker worker image is missing: $WorkerImage"
        Write-Host "Build it now with:"
        Write-Host "  powershell -ExecutionPolicy Bypass -File .\install.ps1 -BuildWorkerImage"
        return
    }

    Write-Host "[*] Building Docker worker image: $WorkerImage"
    docker build -t $WorkerImage .\container
    if ($LASTEXITCODE -ne 0 -and -not (Test-DockerImage $WorkerImage)) {
        throw "Failed to build Docker worker image."
    }
    Write-Host "[+] Docker worker image is ready: $WorkerImage"
}

Write-Host "CyberCTF Agent installer"
Write-Host "Root: $Root"
Write-Host ""

Ensure-Uv
Ensure-Docker
Ensure-DotEnv

Write-Host "[*] Installing Python dependencies..."
uv sync --project frank1q22
if ($LASTEXITCODE -ne 0) {
    throw "uv sync failed."
}
Write-Host "[+] Python dependencies are ready."

Ensure-WorkerImage

Write-Host ""
Write-Host "[=] Installation finished."
Write-Host "Edit .env and set OPENAI_API_KEY / OPENAI_BASE_URL / LLM_MODEL if needed."
Write-Host "Start CyberCTF Agent:"
Write-Host "  powershell -ExecutionPolicy Bypass -File .\scripts\start-cyberagent.ps1 -Mode $Mode -Port $Port"

if ($Start) {
    Write-Host ""
    Write-Host "[*] Starting CyberCTF Agent..."
    & powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\start-cyberagent.ps1 -Mode $Mode -Port $Port
}
