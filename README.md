# CyberCTF Agent

CyberCTF Agent is a CTF solving agent built on
[oritera/Cairn](https://github.com/oritera/Cairn). The previous runtime, UI,
logs, skills, and local tooling have been replaced with a compact fact-graph
solver. Model configuration is kept in `.env`, `.env.example`, and
`config/settings.yaml`.

The runtime uses Cairn's fact graph:

- `Fact`: verified challenge evidence.
- `Intent`: one high-value exploration direction.
- `Hint`: operator guidance injected during solving.

Workers run in isolated Kali/CyberCTF containers and communicate only through the
server graph.

Before the first model worker runs, CyberCTF Agent performs a deterministic Web
preflight for HTTP/HTTPS origins. The preflight records route, form, debug,
response-shape, and parser-boundary signals as graph hints. High-signal
anomalies are routed through a strategy registry, so new checks can be added as
families instead of hard-coding one payload into the prompt. If a strategy
proves control and extracts a flag, the preflight can conclude and complete the
project without waiting for an operator hint.

## Quick Start

One-command install for Windows:

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1 -InstallPrerequisites
```

This checks `uv`, Docker Desktop, Python dependencies, `.env`, and the worker
image. It will install missing prerequisites through `winget` when possible.

First Docker setup builds the CTF worker image. This image is large and can take
several minutes:

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1 -BuildWorkerImage
```

Start the UI and dispatcher:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\start-cyberagent.ps1 -Mode docker
```

Or install and start in one command:

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1 -InstallPrerequisites -BuildWorkerImage -Start
```

The web graph UI opens at `http://127.0.0.1:8000`. Use **Create Challenge**,
paste the target URL/host/port/file path, and click **Create & Start**. Title
and goal are filled automatically; category and hints are optional.

If port `8000` is already occupied:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\start-cyberagent.ps1 -Mode docker -Port 8001
```

Local non-Docker mode is available for development:

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Mode local
powershell -ExecutionPolicy Bypass -File .\scripts\start-cyberagent.ps1 -Mode local
```

CLI project creation is still available:

```bash
uv run --project frank1q22 cyberagent solve \
  --title "baby-web" \
  --origin "http://challenge.local:8080" \
  --goal "Find and verify the flag"
```

Inspect progress:

```bash
uv run --project frank1q22 cyberagent status
uv run --project frank1q22 cyberagent show <project_id>
uv run --project frank1q22 cyberagent hint <project_id> "Focus on the JWT cookie"
```

The web graph UI is available at `http://127.0.0.1:8000`.

If you want the old split process mode, run these in two shells:

```bash
uv run --project frank1q22 cyberagent serve --host 127.0.0.1 --port 8000
uv run --project frank1q22 cyberagent dispatch --config dispatch.yaml
```

## Share Package

Create a clean zip for sharing:

```powershell
powershell -ExecutionPolicy Bypass -File .\package.ps1 -IncludeRootFolder
```

The package is written to `dist\CyberCTF-Agent-*.zip`. It excludes local
secrets, databases, logs, virtual environments, Docker data, caches, and build
artifacts. The receiver should unzip it and run:

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1 -InstallPrerequisites
```

If the receiver uses an OpenAI-compatible Claude relay, configure it during
install:

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1 `
  -InstallPrerequisites `
  -OpenAIBaseUrl "https://your-provider.example/v1" `
  -OpenAIApiKey "sk-your-key" `
  -LLMModel "claude-opus-4-6-thinking" `
  -BuildWorkerImage
```

The installer keeps model settings in `.env`. Do not share `.env`.

## Docker Compose

```bash
docker compose up --build
```

The compose setup starts:

- `cyberagent-server` on port `8000`
- `cyberagent-dispatcher`, using `.env` model variables

Project data is persisted under `./datas/cyberagent/`.

## Model Config

Required:

```env
LLM_MODEL=claude-opus-4-6-thinking
OPENAI_BASE_URL=https://your-provider.example/v1
OPENAI_API_KEY=sk-...
CYBERAGENT_WORKER_TYPE=claudecode
ANTHROPIC_BASE_URL=https://your-provider.example
ANTHROPIC_AUTH_TOKEN=${OPENAI_API_KEY}
ANTHROPIC_API_KEY=${OPENAI_API_KEY}
```

`dispatch.yaml` expands `${VAR}` and `${VAR:-default}` placeholders from `.env`
before validation. The default shared install uses the Claude Code worker
because the CTF worker currently calls Anthropic Messages-compatible models.

## CTF Customization

CTF behavior lives in:

- `frank1q22/src/frank1q22/dispatcher/prompts/ctf/`
- `frank1q22/src/frank1q22/dispatcher/ctf/web_probe.py`
- `container/AGENTS.md`
- `container/.agents/skills/ctf-actions/SKILL.md`
- `dispatch.yaml`

Relevant runtime toggles:

```env
CYBERAGENT_AUTO_PROBE=true
CYBERAGENT_AUTO_PROBE_TIMEOUT=25
```

Build a customized worker image when you need a different toolchain:

```bash
docker build -t cyberagent-ctf-worker:latest container
```

Then set:

```env
CYBERAGENT_WORKER_IMAGE=cyberagent-ctf-worker:latest
```

## License

This project is derived from Cairn and keeps the upstream AGPL-3.0 license.
