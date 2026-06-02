param(
    [string]$Mode = "",
    [string]$HostName = "127.0.0.1",
    [int]$Port = 8000,
    [string]$Config = "dispatch.yaml",
    [string]$WorkerImage = "",
    [switch]$BuildWorkerImage,
    [switch]$NoOpenUi,
    [switch]$SkipSync
)

$ErrorActionPreference = "Stop"

if ($Mode -and $Mode -notin @("local", "docker")) {
    throw "Mode must be local or docker."
}

$Root = Resolve-Path (Join-Path $PSScriptRoot "..")
Set-Location $Root

if ($Mode) {
    $env:CYBERAGENT_EXECUTION_MODE = $Mode
}

function Get-DotEnvValue {
    param([string]$Name)
    $envPath = Join-Path $Root ".env"
    if (-not (Test-Path $envPath)) {
        return ""
    }
    $line = Get-Content $envPath | Where-Object { $_ -match "^\s*$([regex]::Escape($Name))\s*=" } | Select-Object -First 1
    if (-not $line) {
        return ""
    }
    return (($line -split "=", 2)[1]).Trim().Trim('"').Trim("'")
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

function Test-DockerImage {
    param([string]$Image)
    return (Invoke-NativeQuiet -FilePath "docker" -Arguments @("image", "inspect", $Image)) -eq 0
}

function Test-DockerDaemon {
    return (Invoke-NativeQuiet -FilePath "docker" -Arguments @("info")) -eq 0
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
        Start-Process -FilePath $dockerDesktop -WindowStyle Hidden
    }
    return $true
}

function Assert-DockerDaemon {
    if (Test-DockerDaemon) {
        return
    }

    Write-Host "Docker daemon is not reachable. Trying to start Docker Desktop..."
    $started = Start-DockerDesktop
    if ($started) {
        for ($i = 0; $i -lt 90; $i++) {
            Start-Sleep -Seconds 1
            if (Test-DockerDaemon) {
                Write-Host "Docker daemon is ready."
                return
            }
        }
    }

    $context = Get-DockerContextName
    throw @"
Docker daemon is not reachable.

Current Docker context: $context

Start Docker Desktop, wait until it says the engine is running, then retry:
  powershell -ExecutionPolicy Bypass -File .\scripts\start-cyberagent.ps1 -Mode docker

If Docker Desktop is already running, check it with:
  docker context ls
  docker info
"@
}

function Get-DockerContextName {
    $oldErrorActionPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = "Continue"
        $context = & docker context show 2>$null
        if ($LASTEXITCODE -eq 0 -and $context) {
            return $context
        }
    } catch {
    } finally {
        $ErrorActionPreference = $oldErrorActionPreference
    }
    return "unknown"
}

function Get-PortOwnerSummary {
    param(
        [string]$Address,
        [int]$Port
    )
    $connections = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
        Where-Object {
            $_.LocalAddress -in @($Address, "0.0.0.0", "::") -or
            ($Address -in @("127.0.0.1", "localhost") -and $_.LocalAddress -in @("127.0.0.1", "::1"))
        }
    if (-not $connections) {
        return @()
    }
    $processes = @()
    foreach ($ownerPid in ($connections | Select-Object -ExpandProperty OwningProcess -Unique)) {
        if ($ownerPid -le 0) {
            continue
        }
        $proc = Get-Process -Id $ownerPid -ErrorAction SilentlyContinue
        $processes += [pscustomobject]@{
            Id = $ownerPid
            Name = if ($proc) { $proc.ProcessName } else { "unknown" }
            Path = if ($proc) { $proc.Path } else { "" }
        }
    }
    return $processes
}

function Assert-PortAvailable {
    param(
        [string]$Address,
        [int]$Port
    )
    $owners = @(Get-PortOwnerSummary -Address $Address -Port $Port)
    if ($owners.Count -eq 0) {
        return
    }
    $ownerLines = ($owners | ForEach-Object {
        "  PID $($_.Id) $($_.Name) $($_.Path)"
    }) -join "`n"
    $nextPort = $Port + 1
    throw @"
Port ${Address}:$Port is already in use.

Owner:
$ownerLines

Use another port:
  powershell -ExecutionPolicy Bypass -File .\scripts\start-cyberagent.ps1 -Mode docker -Port $nextPort

Or stop the old process if it is no longer needed:
  Stop-Process -Id <PID>
"@
}

$effectiveMode = if ($Mode) { $Mode } elseif ($env:CYBERAGENT_EXECUTION_MODE) { $env:CYBERAGENT_EXECUTION_MODE } else { Get-DotEnvValue "CYBERAGENT_EXECUTION_MODE" }
$effectiveMode = if ($effectiveMode) { $effectiveMode } else { "local" }

if ($WorkerImage) {
    $env:CYBERAGENT_WORKER_IMAGE = $WorkerImage
}

if ($effectiveMode -eq "docker") {
    Assert-DockerDaemon

    $effectiveImage = if ($env:CYBERAGENT_WORKER_IMAGE) { $env:CYBERAGENT_WORKER_IMAGE } else { Get-DotEnvValue "CYBERAGENT_WORKER_IMAGE" }
    $effectiveImage = if ($effectiveImage) { $effectiveImage } else { "cyberagent-ctf-worker:latest" }

    if ($BuildWorkerImage) {
        $effectiveImage = "cyberagent-ctf-worker:latest"
        $env:CYBERAGENT_WORKER_IMAGE = $effectiveImage
        docker build -t $effectiveImage .\container
        if ($LASTEXITCODE -ne 0) {
            if (Test-DockerImage $effectiveImage) {
                Write-Warning "Docker build returned a non-zero status, but $effectiveImage exists. Continuing."
            } else {
                throw "Failed to build Docker worker image."
            }
        }
    } elseif (-not (Test-DockerImage $effectiveImage)) {
        throw @"
Docker worker image not found: $effectiveImage

First-time Docker setup:
  powershell -ExecutionPolicy Bypass -File .\scripts\start-cyberagent.ps1 -Mode docker -BuildWorkerImage

Or use an existing image:
  powershell -ExecutionPolicy Bypass -File .\scripts\start-cyberagent.ps1 -Mode docker -WorkerImage your-image:tag
"@
    }
}

Assert-PortAvailable -Address $HostName -Port $Port

if (-not $SkipSync) {
    & uv sync --project frank1q22
}

$RunArgs = @(
    "run",
    "--project", "frank1q22",
    "cyberagent",
    "run",
    "--host", $HostName,
    "--port", $Port,
    "--config", $Config
)

if ($NoOpenUi) {
    $RunArgs += "--no-open-ui"
}

& uv @RunArgs
