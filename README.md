<div align="center">

<img src="README/cyberctf-banner.svg" alt="CyberCTF Agent" width="100%" />

<br/>

# CyberCTF Agent

### 把每一次解题，收敛成一张**可审计的事实图**

<sub>An open-source, graph-driven CTF-solving agent for authorized security training, challenge replay, and agent-workflow research.</sub>

<br/>

`OPEN SOURCE` · `AGPL-3.0` · `授权 CTF 训练`

[![License](https://img.shields.io/badge/License-AGPL_v3-19d8ff?style=flat-square)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.11+-19d8ff?style=flat-square)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/Server-FastAPI-4df06d?style=flat-square)](https://fastapi.tiangolo.com/)
[![Worker](https://img.shields.io/badge/Worker-Kali_容器-8d6bff?style=flat-square)](#04--顶层架构)
[![Tests](https://img.shields.io/badge/Tests-57_passing-4df06d?style=flat-square)](#可靠性)
[![UI](https://img.shields.io/badge/UI-实时事实图-ffb451?style=flat-square)](#06--图可视化界面)

**[数据模型](#02--数据模型)** · **[调度循环](#03--调度循环)** · **[顶层架构](#04--顶层架构)** · **[命令行](#05--命令行)** · **[界面](#06--图可视化界面)** · **[快速开始](#快速开始)**

<br/>

<img src="site/preview/desktop-hero.png" alt="CyberCTF Agent — Live Fact Graph" width="90%" />

<sub><code>// live fact graph</code> — origin 经 Fact 与 Intent 一路推进到 goal，每个节点都可点、可回放、可审计。</sub>

</div>

<br/>

---

## 01 · 为什么不是又一个长 prompt

大多数 LLM CTF 项目走同一条路：塞个长 prompt 给模型，让它一边自言自语一边调工具。**过程没有节点，失败没有锚点，复盘只能靠人读 transcript。** 这里换了一条路——把解题过程建模成一张有因果关系的有向图。

<div align="center">

| `// 传统 LLM Agent` | `// CyberCTF Agent` |
|:--|:--|
| 一个长 prompt 塞满目标与工具，模型循环 reasoning | 过程被切成节点：每个事实是 **Fact**，每个方向是 **Intent** |
| 决策与执行混在同一段自述里，无法单独调度 | 决策与执行分离：`reason` 看全图，`explore` 只盯一条 |
| 失败信息被后续输出覆盖，负向经验直接丢失 | **失败也是事实**：以新 Fact 落图，永不被覆盖 |
| 复盘只能靠人从头读一遍 transcript | 全程可审计、可 kill、可从任意节点复盘 |

</div>

<br/>

## 02 · 数据模型

> **三种节点，一张超图。** 它们是黑板上的三种笔迹：验证过的证据、待探索的方向、来自操作员的意图。

<table>
<tr>
<td width="33%" valign="top">

### 🟢 `Fact` · 事实
一条经过验证的挑战证据，**不可变**。从 `origin` 一路长到 `goal`，携带 artifacts 与 verified 标记。「shell 断了」也是一条新 Fact——时序本身就是状态。

<sub>`credential` `endpoint` `service` `file` `flag` `anomaly` `note`</sub>

</td>
<td width="33%" valign="top">

### 🟣 `Intent` · 意图
一个高价值探索方向。作为**超边**连接一组来源事实（`from ≥ 1`）指向一个结论（`to`，尚无结论时为 null），保留 creator 与 worker。

<sub>`from_[]` `to?` `creator` `worker` `heartbeat`</sub>

</td>
<td width="33%" valign="top">

### 🟠 `Hint` · 提示
求解中注入的操作员指导。不参与图的因果推导，扮演「指挥官意图」，为 worker 的自主决策提供方向约束。

<sub>`operator` `mission-command` `injected`</sub>

</td>
</tr>
</table>

<br/>

## 03 · 调度循环

每个 worker 跑的就是一次 **OODA**（Observe-Orient-Decide-Act）：读图 → 判断 → 声明 Intent → 执行 → 落 Fact。而在第一个模型 worker 启动前，一条**确定性流水线**已经先行。

```mermaid
flowchart LR
    P["00 · Web Preflight<br/>确定性侦察"] --> R["01 · reason<br/>看全图，产 Intent"]
    R --> E["02 · explore<br/>盯一条 Intent 执行"]
    E --> F["03 · Fact 落图<br/>成败皆留存"]
    F --> R
    F --> G["04 · completed<br/>命中 goal"]
    P -. "撞到 flag 直接结题" .-> G
```

> **不靠 LLM，也能先解一层。** 对 HTTP/HTTPS origin 做不依赖模型的侦察：`classify` + `web_probe` 把路由、表单、调试泄露、响应形态、解析边界信号沉淀成图上 hint。高信号异常走策略注册表——**命中即可直接结题，整道题 0 token。**

`route` 路由与端点 · `form` 输入面 · `debug` 调试泄露 · `response-shape` 响应形态 · `parser-boundary` 解析边界异常

<br/>

## 04 · 顶层架构

> 进程拓扑上钉住两件事：**Server 不做任何决策**（所有「想」的部分外包给容器里的 LLM CLI）；**Worker 与 Server 从不直接通信**，中间由 Dispatcher 翻译。

```mermaid
flowchart LR
    subgraph 用户面
        LAND["🏠 官网首页<br/>127.0.0.1:8000/"]
        UI["🕸️ 控制台<br/>127.0.0.1:8000/app"]
        CLI["⌨️ CLI"]
    end
    subgraph "FastAPI Server · 校验 / 写库 / 管超时"
        API["/projects · /intents · /hints<br/>/reason · /complete · /reopen · /events"]
        DB[("SQLite · WAL")]
        API --> DB
    end
    subgraph "Dispatcher · 单进程多线程"
        LOOP["DispatcherLoop"]
        T["bootstrap · reason · explore"]
        LOOP --> T
    end
    subgraph "Kali / CyberCTF Worker · 完全隔离"
        W["claude / codex / pi CLI<br/>nmap · sqlmap · pwntools · nuclei · ffuf · ghidra"]
    end
    LAND & UI & CLI -- HTTP --> API
    LOOP -- HTTP --> API
    T -- docker exec --> W
    W -- "写 result.json" --> T
    T -- "conclude / create_intent / complete" --> API
```

| 组件 | 角色 | 关键词 |
|:--|:--|:--|
| **FastAPI Server** | 校验 · 写库 · 管超时（零决策） | `/projects` `/intents` `/reason` `/complete` `/reopen` `/export` `/events` |
| **Dispatcher** | 翻译 worker JSON 为图操作，管心跳/预算/轨迹 | `DispatcherLoop` `HeartbeatLease` `TraceWriter·JSONL` `BudgetTracker` |
| **Worker 容器** | 隔离运行 LLM CLI 与安全工具链，能跑/能 kill/能审计 | `claude · codex · pi` `nmap · sqlmap · pwntools · nuclei · ffuf` |

<br/>

## 05 · 命令行

Web UI 与 CLI 共享同一套 server 协议。喜欢终端的人，全流程都能在命令行里完成。

```bash
uv run --project frank1q22 cyberagent solve \
  --title "baby-web" \
  --origin "http://challenge.local:8080" \
  --goal "Find and verify the flag"

uv run --project frank1q22 cyberagent status            # 查看所有项目进度
uv run --project frank1q22 cyberagent show <project_id>  # 展开单个事实图
uv run --project frank1q22 cyberagent hint <project_id> "Focus on the JWT cookie"
```

<br/>

## 06 · 图可视化界面

| 路径 | 用途 |
|:--|:--|
| `http://127.0.0.1:8000/` | **官网首页** — 产品介绍、架构说明、进入控制台的入口 |
| `http://127.0.0.1:8000/app` | **控制台** — 事实图、时间线、项目创建与回放 |

浏览器打开 **`/app`**，整张事实图实时铺开。点开任意节点，就能看到它是被哪条 Intent、哪个 worker 产出的——**看得见的推理，点得开的证据。** 控制台左上角有「官网首页」可回到 `/`。

<div align="center">
<img src="site/preview/desktop-full.png" alt="CyberCTF Agent 完整界面" width="90%" />
<br/>
<sub>左侧因果图 · 右侧详情 / 时间线 / 日志 · 顶部回放与快照。UI 走 SSE 实时更新，仅在图变化时刷新。</sub>
</div>

<br/>

## 07 · 理论底座

协议里几乎每一处「看起来奇怪」的设计——为什么 Fact 不可变、为什么 Intent 保留 worker 字段、为什么 reason 是项目级锁——都能在四个经典概念上找到出处。

<div align="center">

| `Hearsay-II · 1970s` | `Stigmergy` | `Boyd · OODA` | `Mission Command` |
|:--|:--|:--|:--|
| **黑板架构** | **信息素协调** | **观察-判断-决策-行动** | **任务式指挥** |
| 多个专家往共享内存写，无中央调度 | Agent 不直接通信，只改环境（写图） | 每个 worker 跑一次 OODA 环 | 上层只下 goal，worker 自主决策 |

</div>

<br/>

---

## 快速开始

> [!TIP]
> Windows 一键安装脚本会检查 `uv`、Docker Desktop、Python 依赖、`.env` 与 worker 镜像，缺失项尽量通过 `winget` 自动补齐。

```powershell
# 1) 安装依赖
powershell -ExecutionPolicy Bypass -File .\install.ps1 -InstallPrerequisites

# 2) 构建 CTF worker 镜像（首次较大，需几分钟）
powershell -ExecutionPolicy Bypass -File .\install.ps1 -BuildWorkerImage

# 3) 一键起 UI + 调度器
powershell -ExecutionPolicy Bypass -File .\scripts\start-cyberagent.ps1 -Mode docker
```

或**三合一**：

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1 -InstallPrerequisites -BuildWorkerImage -Start
```

浏览器打开 `http://127.0.0.1:8000/` 看官网，点 **进入控制台**（或直接访问 `http://127.0.0.1:8000/app`）→ **Create Challenge** → 贴上目标 URL / host:port / 文件路径 → **Create & Start**。标题和目标自动填好，类型和 hints 可选。

<details>
<summary><b>Linux / Docker Compose</b></summary>

```bash
docker compose up --build
# cyberagent-server      → :8000
# cyberagent-dispatcher  → 读取 .env 模型变量
# 数据持久化            → ./datas/cyberagent/
```

</details>

<details>
<summary><b>本地非 Docker 开发模式</b></summary>

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Mode local
powershell -ExecutionPolicy Bypass -File .\scripts\start-cyberagent.ps1 -Mode local
```

</details>

<details>
<summary><b>老式双进程模式</b>（分开跑 server 与 dispatcher）</summary>

```bash
uv run --project frank1q22 cyberagent serve --host 127.0.0.1 --port 8000
uv run --project frank1q22 cyberagent dispatch --config dispatch.yaml
```

</details>

<br/>

## 配置

### 模型

```env
LLM_MODEL=claude-opus-4-6-thinking
OPENAI_BASE_URL=https://your-provider.example/v1
OPENAI_API_KEY=sk-...
CYBERAGENT_WORKER_TYPE=claudecode
ANTHROPIC_BASE_URL=https://your-provider.example
ANTHROPIC_AUTH_TOKEN=${OPENAI_API_KEY}
ANTHROPIC_API_KEY=${OPENAI_API_KEY}
```

> `dispatch.yaml` 会在校验前展开 `.env` 里的 `${VAR}` / `${VAR:-default}`。默认共享安装用 Claude Code worker（CTF worker 目前调 Anthropic Messages 兼容模型）。

### CTF 行为

CTF 逻辑分布在 `dispatcher/prompts/ctf/`、`dispatcher/ctf/web_probe.py`、`container/AGENTS.md`、`dispatch.yaml`。

```env
CYBERAGENT_AUTO_PROBE=true          # 开启确定性 Web 预检
CYBERAGENT_AUTO_PROBE_TIMEOUT=25    # 预检超时（秒）
CYBERAGENT_WORKER_IMAGE=cyberagent-ctf-worker:latest
```

### API 安全（可选）

默认无鉴权（本地 `127.0.0.1` 足够安全）。暴露到 `0.0.0.0` / Docker 时设一个共享 token——Dispatcher 自动复用同一变量，UI 在 **本地偏好 → API 令牌** 填入即可。`/`、`/app`、`/health`、`/static` 始终免鉴权（官网与控制台页面可正常加载）。

```env
FRANK1Q22_API_TOKEN=change-me                 # API 路由要求 Bearer / X-API-Token
FRANK1Q22_CORS_ORIGINS=https://ui.example     # 可选 CORS 允许来源（空=同源）
```

### 可观测

- `GET /health` → `{"status":"ok"}`（DB 不可达返回 503），适配容器存活探针。
- UI 通过 `GET /projects/{id}/events`（SSE）实时更新，仅在图变化时刷新；不支持 EventSource 时自动降级轮询。
- 设 `CYBERAGENT_TRACE_PATH` 后每个任务落一条 JSONL span，用 `cyberagent trace-report <trace.jsonl>` 聚合解题率与耗时分布。

<br/>

## 可靠性

- ✅ **57 passing** —— 协议层 TestClient 集成测试（完整生命周期 + 403/409 语义 + ETag/304 + 鉴权 + SSE）、Preflight、图上下文、分类器、输出解析。
- 🔒 SQLite `WAL` + `busy_timeout`，并发写不锁死。
- ♻️ `conclude` 幂等、`stopped` 硬停即时清锁、心跳有宽限也有硬死。

```bash
uv run --project frank1q22 --with pytest --with httpx python -m pytest frank1q22/tests -q
```

<br/>

## 安全与授权

> [!WARNING]
> **CyberCTF Agent 仅用于「已获授权」的安全训练、赛题复盘与 agent 工作流研究。**
> Dispatcher 不判断外部授权——它假设每个 project 的 origin 与 hint 都描述了一个**已授权的 CTF 范围**，并把该范围交给 Worker。Worker 必须把所有探索**严格限制在该范围内**。请勿用于任何未经授权的目标。

<br/>

## 许可与致谢

CyberCTF Agent 是 [oritera/Cairn](https://github.com/oritera/Cairn) 的 **AGPL-3.0 衍生项目**。本仓库的公开产品品牌、文档与宣传素材使用 CyberCTF Agent 名称；上游署名与 AGPL-3.0 许可证均保留以符合合规要求。

<div align="center">
<br/>
<img src="README/cyberctf-ui.svg" alt="Fact graph workflow" width="80%" />
<br/>
<sub>© 2026 frank1q22 / cyberctf-agent · 面向授权安全训练 · Built with 🕸️ fact graphs.</sub>
</div>
