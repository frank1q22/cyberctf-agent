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
    [string]$AnthropicBaseUrl = ""
)

$ErrorActionPreference = "Stop"
$script = Join-Path $PSScriptRoot "scripts\install-cyberagent.ps1"
$childArgs = @(
    "-NoProfile",
    "-ExecutionPolicy", "Bypass",
    "-File", $script,
    "-Mode", $Mode,
    "-Port", $Port,
    "-WorkerType", $WorkerType
)

if ($InstallPrerequisites) { $childArgs += "-InstallPrerequisites" }
if ($BuildWorkerImage) { $childArgs += "-BuildWorkerImage" }
if ($SkipWorkerImage) { $childArgs += "-SkipWorkerImage" }
if ($Start) { $childArgs += "-Start" }
if ($OpenAIBaseUrl) { $childArgs += @("-OpenAIBaseUrl", $OpenAIBaseUrl) }
if ($OpenAIApiKey) { $childArgs += @("-OpenAIApiKey", $OpenAIApiKey) }
if ($LLMModel) { $childArgs += @("-LLMModel", $LLMModel) }
if ($AnthropicBaseUrl) { $childArgs += @("-AnthropicBaseUrl", $AnthropicBaseUrl) }

& powershell @childArgs
exit $LASTEXITCODE
