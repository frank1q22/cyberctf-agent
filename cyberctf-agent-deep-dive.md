# 把 LLM CTF Agent 做成一张可审计的事实图——CyberCTF Agent 源码剖析

> 项目地址:本仓库根目录,主代码包 `frank1q22/src/frank1q22/`,文档 `docs/specs/server-protocol.md`。
> 文章里所有路径和行号都对应仓库内真实文件,方便逐处对照。

---

## 0. 开篇

LLM 解 CTF 的项目不少,大多走一条路:塞个长 prompt 给模型,让它一边自言自语一边调工具。问题也是同一个:整道题的过程只是一段文字,过程没有节点,失败没有锚点,复盘只能靠人读 transcript。

这套 CyberCTF Agent 走的是另一条路——**把解题过程建模成一张有因果关系的有向图**,模型只负责"读图、做决定、产出新事实",图的一致性由一个独立的 FastAPI Server 维护。下面这篇,把它的设计、调度循环、Web Preflight、容器执行、心跳与契约,挨个拆一遍。

读完会有的收获:

- 一个把"对话式 Agent"重写成"图驱动 Agent"的可参考骨架;
- 一个不靠 LLM 就能解掉一部分 web 题的确定性侦察流水线;
- 一套真在跑、能 kill、能审计的 LLM Worker 沙箱实践。

---

## 1. 它在解决什么问题

直接看一个对比图。

```mermaid
flowchart LR
    subgraph 传统["传统 LLM Agent"]
      A1[长 prompt<br/>含目标 + 工具说明] --> A2[模型循环 reasoning]
      A2 --> A3[调用 tools]
      A3 --> A2
      A2 --> A4[一段最终回答]
    end
    subgraph 本项目["CyberCTF Agent"]
      B1[Fact Graph<br/>origin · goal · f001 · f002 ...] --> B2[reason 任务<br/>看全图, 产 Intent]
      B2 --> B3[explore 任务<br/>一条 Intent 跑一次]
      B3 --> B4[新 Fact 落图]
      B4 --> B1
      B1 --> B5{某条 Intent.to == goal?}
      B5 -- 是 --> B6[completed]
    end
```

差别在几个地方:

- **过程被切成节点**。每次模型产出一个事实就是一个 Fact,每个探索方向是一条 Intent,从 `origin` 一直长到 `goal`。
- **决策和执行是分离的**。`reason` 看全图想"下一步该干什么",`explore` 只盯一个 Intent 去执行。两者甚至不一定是同一个 worker。
- **失败也是事实**。`shell 已断开`、`SQLi 在编码边界报错` 这种"负向"信息也以新 Fact 形式存在,不会被覆盖丢失。

这是它最值得拿出来讲的地方。

---

## 2. 理论底座(一句话顶一段)

文档 `docs/specs/server-protocol.md` 把这套设计直接归到了几个老概念上,我顺着抄一遍:

- **黑板架构(Blackboard, Hearsay-II, 1970s)**。一块共享内存,多个专家各自往上面写,没有中央调度。Fact/Intent/Hint 就是黑板上的三种内容物。
- **Stigmergy(信息素协调)**。Agent 之间不直接通信,只是改环境(写图),其他 Agent 读图后再决策。
- **OODA(Observe-Orient-Decide-Act)**。每个 worker 跑的就是一次 OODA:读图 → 判断 → 声明 Intent → 执行 → 落 Fact。
- **任务式指挥(Mission Command)**。上层只下达 goal,worker 自主决策,Hint 扮演"指挥官意图"。

这几条不是凑数。它直接决定了协议里几乎所有"看起来奇怪"的设计——比如为什么 Fact 不可变、为什么 Intent 要保留 `worker` 字段、为什么 `reason` 是项目级的锁。下面会一处一处对上。

---

## 3. 顶层架构

先看进程拓扑。`cyberagent run` 默认把三件事同进程跑起来:FastAPI server、Dispatcher loop(后台线程)、自动开浏览器的小线程。

```mermaid
flowchart LR
    subgraph 用户面["人 / CLI / Web UI"]
        UI[Web Graph UI<br/>127.0.0.1:8000]
        CLI[cyberagent solve · status · hint]
    end

    subgraph Server["FastAPI Server (frank1q22.server)"]
        APP[app.py]
        R1["/projects · /intents · /hints<br/>/reason · /complete · /reopen<br/>/export?format=yaml|timeline"]
        SVC[services.py<br/>幂等 · 心跳 · 超时清理]
        DB[(SQLite<br/>WAL 模式)]
        APP --> R1 --> SVC --> DB
    end

    subgraph Dispatcher["Dispatcher (单进程, 多线程)"]
        LOOP[DispatcherLoop<br/>scheduler/loop.py]
        PRE[Preflight: classify + web_probe]
        TASKS["tasks/<br/>bootstrap · reason · explore"]
        HB[HeartbeatLease]
        TRC[TraceWriter JSONL]
        BUDGET[BudgetTracker]
    end

    subgraph Runtime
        CM[ContainerManager]
        PROC[ManagedProcess]
    end

    subgraph Worker["Kali Worker 容器(每 project 一个或每 task 一个)"]
        CLI2[claude / codex / pi CLI]
        TOOLS[nmap · sqlmap · pwntools<br/>nuclei · ffuf · ghidra · ...]
        RF["/tmp/...result.json<br/>/tmp/...intent-iXXX/"]
    end

    UI -- HTTP --> APP
    CLI -- HTTP --> APP
    LOOP -- HTTP --> APP
    LOOP --> PRE & TASKS
    TASKS --> CM --> PROC
    PROC -- docker exec --> Worker
    Worker --> RF
```

要在脑子里钉住两件事:

1. **Server 没有任何决策逻辑**,它只校验、写库、管超时,所有"想"的部分都外包给容器里的 LLM CLI。
2. **Worker 跟 Server 不直接通信**,worker 只写文件和 stdout。是 Dispatcher 在中间翻译——把 worker 输出的 JSON 翻成图上的 `conclude` / `create_intent` / `complete` 操作。

---

## 4. 数据模型

三种节点,一个超图:

```mermaid
classDiagram
    class Project {
      id : proj_001
      title
      status : active | stopped | completed
      reason : ProjectReason?
    }
    class Fact {
      id : origin | goal | f001 ...
      description
      type : credential|endpoint|service|file|flag|anomaly|note
      artifacts : list[str]
      verified : bool
    }
    class Intent {
      id : i001
      from_ : list[Fact.id]   //  >= 1, 超边
      to : Fact.id?            //  null 表示尚无结论
      description
      creator
      worker        //  超时会清空
      last_heartbeat_at
    }
    class Hint
    Project --> Fact
    Project --> Intent
    Project --> Hint
    Intent --> Fact : to
    Intent ..> Fact : from
```

DDL 直接看代码就行:

```12:84:frank1q22/src/frank1q22/server/db.py
SCHEMA = """\
CREATE TABLE IF NOT EXISTS settings (
    intent_timeout INTEGER NOT NULL DEFAULT 15,
    reason_timeout INTEGER NOT NULL DEFAULT 15
);

INSERT OR IGNORE INTO settings (rowid, intent_timeout, reason_timeout) VALUES (1, 15, 15);

CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL,
    reason_worker TEXT,
    reason_trigger TEXT,
    reason_started_at TEXT,
    reason_last_heartbeat_at TEXT
);
```

有几个点比较反直觉,值得拎出来:

- **Fact 只增不改**。"shell 断了"也是一条新 Fact(比如 `f025`),不是去改 `f003`。时序本身就是状态。
- **Intent 的 `from` 是数组**,因此它是超边——多个 Fact 共同支撑一次探索时,不用强行选一个主 Fact。
- **`Project.reason` 不属于图**。它只是个项目级互斥锁,标"现在有人在做全图规划",防止两个 worker 同时去做 reason。Intent 上的 `worker` 字段是另一把锁,粒度更细。

`facts.artifacts` 这一列后来加上的,通过 `_FACT_MIGRATIONS` 做 lazy `ALTER TABLE`,这种增量迁移在 SQLite 单文件库里挺干净。

---

## 5. 一个项目的一生

```mermaid
stateDiagram-v2
    [*] --> Initial : POST /projects<br/>写入 origin + goal Fact
    Initial --> Preflight : Dispatcher 发现 active
    Preflight --> Bootstrap : classify + web_probe 完成
    Preflight --> Completed : web_probe 直接拿到 flag
    Bootstrap --> Loop : 首批 Fact 落图
    Bootstrap --> Completed : bootstrap 直接 complete

    state Loop {
      [*] --> Reason : facts/hints 增加<br/>或 open_intents → 0
      Reason --> Explore : 产出 N 条新 Intent
      Explore --> Reason : 每条 Intent 结论 → 新 Fact
      Reason --> Completed : reason 判定 goal 满足
    }

    Initial --> Stopped : 人工 stop
    Stopped --> Loop : 人工 resume
    Completed --> Loop : reopen(复盘补 fact)
    Completed --> [*]
```

触发条件全在 `scheduler/loop.py` 里,几个关键判断我贴一下:

- "项目还在初始状态" → 只有 `origin` 和 `goal` 两个 Fact,且没有非 bootstrap 的 Intent;
- "应该跑一次 reason" → `_reason_trigger` 检查上次 checkpoint 之后的差异,facts/hints 计数上涨,或者 `open_intent_count` 掉到 0;
- "可以宣布完成" → 任意一次写 `to=goal` 的 Intent,server 直接把 project status 改 `completed` 并清空 reason lease。

---

## 6. 调度器:DispatcherLoop

这块是发动机。一个文件 1062 行,但读完之后会发现它做的事就两件:**回收已完成的任务**、**决定下一个该派什么**。

### 6.1 一次 tick 做什么

```mermaid
flowchart TD
    A[run loop tick] --> B[_reap_futures<br/>回收任务结果, 写 trace,<br/>更新 unhealthy/rejected 黑名单]
    B --> C[_reap_cleanup_futures<br/>回收容器清理]
    C --> D[client.list_projects]
    D --> E[_initialize_reason_checkpoints<br/>第一次见到 active 项目时建立基线]
    E --> F[_refresh_runtime_projects]
    F --> G[_cancel_inactive_tasks<br/>项目不再 active 就 kill]
    G --> H[_cancel_over_budget_tasks<br/>超出 task 数 / 时间预算就 kill]
    H --> I[_queue_container_cleanups<br/>completed/stopped 异步清容器]
    I --> J[_dispatch_available]
    J --> K[sleep interval]
    K --> A
```

3 秒一轮(`runtime.interval=3`),所有动作都在这个节奏上跑。

### 6.2 怎么决定派谁

`_dispatch_available` 把项目分两堆:已经有任务在跑的项目(running),以及完全空闲的(idle)。running 优先,idle 次之。每一轮反复扫,直到所有人都派满或者池子用光。

```mermaid
flowchart TD
    Start[需要调度] --> M0{"futures >= max_workers ?"}
    M0 -- 是 --> Out[本轮结束]
    M0 -- 否 --> M1[active 项目分两堆]
    M1 --> Running[runtime ∩ active]
    M1 --> Idle[其余 active]
    Running --> P[轮询 running 派任务]
    P -- 派出 --> P
    P -- 全部失败 --> Q{"running_projects >= max_running_projects ?"}
    Q -- 是 --> Out
    Q -- 否 --> R[轮询 idle 派任务]
```

三个上限互相约束:

| 配置项 | 含义 |
|---|---|
| `max_workers` | 整个 dispatcher 同时跑多少任务 |
| `max_running_projects` | 同时让多少个项目处于"运行中"状态 |
| `max_project_workers` | 单个项目最多并发几个 explore |

`config.py` 里强约束 `max_project_workers <= max_workers`,在 `validate_workers` 里校验。

### 6.3 派哪一类任务

```mermaid
flowchart TD
    S[get_project] --> S1{status != active ?}
    S1 -- 是 --> X[skip]
    S1 -- 否 --> S2{是不是初始状态?}
    S2 -- 是 --> Pre[跑 Preflight: classify → web_probe]
    Pre --> Boot[_dispatch_bootstrap]
    S2 -- 否 --> S3{有未认领的 Intent?}
    S3 -- 是 --> Exp[_dispatch_explore<br/>取最新一条]
    S3 -- 否 --> S4{project.reason 已被人抢?}
    S4 -- 是 --> X
    S4 -- 否 --> S5[算 _reason_trigger]
    S5 -- 有变化 --> Rsn[_dispatch_reason]
    S5 -- 无变化 --> X
```

这棵树的优先级是:**Preflight > bootstrap > explore > reason**。explore 优先于 reason 这件事很关键——意味着只要还有具体方向没跑完,就先把执行做掉,而不是再叫规划员开会。

### 6.4 几个工程上值得偷的细节

**(1) Worker 黑名单两套**

```python
worker_unhealthy_until: dict[str, float]                                  # worker 级
worker_rejected_until: dict[tuple[str, str, str], float]                  # (project, task_type, worker) 级
```

模型挂了一次,整个 worker 进 cooldown;模型 reject 了某个项目的某种任务,只对这一组打标。粒度差异背后的假设很直接:`unhealthy` 通常是 API/账号问题,`rejected` 通常是 prompt/题型不合。

**(2) Best-of-N**

```20:34:frank1q22/src/frank1q22/dispatcher/scheduler/worker_select.py
def choose_workers(
    candidates: list[WorkerConfig],
    running_counts: dict[str, int],
    n: int = 1,
) -> list[WorkerConfig]:
    ordered = choose_worker(candidates, running_counts)
    return ordered[: max(1, n)]
```

10 行不到的东西,但思路对——`(priority, running_count, random)` 排序后取前 N 个再随机一个。N=1 退化为严格优先级,N>1 是为后续做 per-intent racing 留的接口。

**(3) 日志状态机**

`_log_changed(scope, level, msg, *args)` 把 (level, msg, args) 当指纹,跟上次一样就吞掉。3 秒一轮,如果哪个项目一直在"等 worker",log 也只会打一次。这种小工具一旦你的系统是 polling 架构,基本是救命的。

**(4) Trace + Budget 双轨**

每个任务完成时写一条 JSONL span(`runtime/trace.py`),适合下游做 A/B、算成本。同时 `ProjectBudgetTracker` 提供软上限:任务数或墙钟超了,把这项目所有还在跑的任务 cancel 掉,后续也不再派——LLM 项目里没这个早晚要烧钱。

---

## 7. 案例:不靠 LLM 也能解一道 Web 题

`dispatcher/ctf/{classify,preflight,web_probe}.py` 是我个人觉得这套项目最有趣的一段。它在 LLM 上场之前,先用一套确定性流水线把"显而易见"的事做掉,顺便把 LLM 真正要看的 Hint 准备好。

```mermaid
flowchart TD
    Init[Initial Project] --> P1[ClassifyPlugin]
    P1 --> P1a{看 origin 字符串}
    P1a -- "http(s)://..." --> P1b[category = web<br/>不写 hint, 留给 web_probe]
    P1a -- ".elf / .bin / .so" --> P1c[pwn]
    P1a -- ".exe / .apk / .py / .c ..." --> P1d[rev]
    P1a -- ".sage 或 RSA/AES 参数" --> P1e[crypto]
    P1a -- ".pcap / .zip / 多媒体" --> P1f[forensics]
    P1a -- "host:port" --> P1g[service]
    P1c & P1d & P1e & P1f & P1g --> P1z[追加中文题型 hint]
    P1b & P1z --> P2[WebProbePlugin]
    P2 -->|HTTP origin| WP[run_web_auto_probe]
    WP --> WP1[抓首页 + 解析 forms]
    WP1 --> WP2[挑 4 个候选 endpoint+param]
    WP2 --> WP3[跑 12 个 ProbeCase]
    WP3 --> WP4[抽信号]
    WP4 --> WP5{页面直接命中 flag\{...\} ?}
    WP5 -- 是 --> Win[fact + complete<br/>整道题不调 LLM]
    WP5 -- 否 --> WP6[按 SIGNAL_TO_STRATEGIES<br/>挑 union 策略族]
    WP6 --> WP7[verify_union_control<br/>试 union schema dump]
    WP7 --> Hints[写若干 Hint<br/>scheduler.apply_preflight_result]
```

### 7.1 ClassifyPlugin:几百字逻辑顶一段 prompt

`classify.py` 整个文件 124 行,核心就一张扩展名→题型表 + 几个正则。HTTP/HTTPS 直接交给 web 探针不写 hint,其他题型各写一条针对性的中文开场提示。例如 pwn:

```python
"pwn": (
    "疑似 Pwn/二进制利用:先用 file/checksec 识别架构与保护(NX/Canary/PIE/RELRO),"
    "用 strings 和反编译(Ghidra/objdump)定位危险函数(gets/read/scanf/printf);"
    "用 pwntools 复现崩溃、求偏移,再据保护构造 ROP/ret2libc 或格式化字符串泄漏,"
    "最后验证拿到 shell 或读出 flag。把异常崩溃/泄漏当作正向信号记录。"
),
```

这些字符串不是写死的开场白,它们是带 marker(`[classify:v1]`)的 Hint,跟运营同学手填的 Hint 平权进入图,reason/explore 都能看到。"把 prompt 工程外置成图上的一等公民",这是个挺好的范式。

### 7.2 WebProbePlugin:把 Payload 升级成"解析器边界"

普通的注入扫描器对一个参数一通乱怼,信号弱,误报多。这个项目换了个思路——按"解析器边界"分类:

| 家族 | 代表 ProbeCase | 试的是什么 |
|---|---|---|
| `quote_boundary` | `2%27` / `2%22` | 单/双引号是否被吃掉 |
| `escape_boundary` | `2%5c%27` | 反斜杠转义奇偶性 |
| `decoder_boundary` | `2%2527` | 是否存在二次 URL 解码 |
| `comment_boundary` | `2%27--+`, `2%27%23` | 注释符是否生效 |
| `expression_boundary` | `2 OR 1=1`, `ORDER BY 6` | 布尔/排序的真假表达 |
| `charset_boundary` | `2%df%27` 等 | GBK 类宽字节绕过 |

每个 Case 对同一个 endpoint 跑一次,然后跟两次 baseline (`?id=1`, `?id=2`) 比对,抓四种信号:**SQL 报错**、**`<pre>` 里出现新的 debug SQL 语句**、**返回行数变化**、**响应长度大幅变化**。

### 7.3 信号 → 策略族

抓到信号之后不是直接报"可能存在 SQL 注入",而是查一张映射表选下一步用哪类 union 探测:

```151:166:frank1q22/src/frank1q22/dispatcher/ctf/web_probe.py
STRATEGY_PREFIXES: dict[str, tuple[str, ...]] = {
    "sql.plain_union": ("-1%20", "0%20"),
    "sql.quote_breakout_union": ("-1%27%20", "-1%22%20"),
    "sql.escape_parity_union": ("-1%5c%27%20", "-1%5c%5c%27%20"),
    "sql.charset_boundary_union": ("-1%df%27%20", "-1%bf%27%20", "-1%c0%27%20"),
}

SIGNAL_TO_STRATEGIES: dict[str, tuple[str, ...]] = {
    "charset_boundary": ("sql.charset_boundary_union",),
    "quote_boundary": ("sql.quote_breakout_union", "sql.plain_union"),
    "escape_boundary": ("sql.escape_parity_union", "sql.quote_breakout_union"),
    "decoder_boundary": ("sql.quote_breakout_union", "sql.escape_parity_union"),
    "comment_boundary": ("sql.quote_breakout_union",),
    "expression_boundary": ("sql.plain_union", "sql.quote_breakout_union"),
}
```

这两张表就是整个 web preflight 的"插件接口"——以后想加新的注入家族(比如 boolean blind、time-based),只要往两张表里塞一行,主流程不动。

```mermaid
flowchart LR
    Sig1[charset_boundary] --> Strat1[sql.charset_boundary_union]
    Sig2[quote_boundary] --> Strat2[sql.quote_breakout_union]
    Sig2 --> Strat3[sql.plain_union]
    Sig3[escape_boundary] --> Strat4[sql.escape_parity_union]
    Sig3 --> Strat2
    Sig4[decoder_boundary] --> Strat2
    Sig4 --> Strat4
    Sig5[comment_boundary] --> Strat2
    Sig6[expression_boundary] --> Strat3
    Sig6 --> Strat2

    Strat1 & Strat2 & Strat3 & Strat4 --> Verify[verify_union_control<br/>确定列数 + 取样本行]
    Verify --> Dump[try_union_schema_dump]
    Dump --> WriteFact[fact_description<br/>complete_description?]
```

### 7.4 撞着 flag 就直接完成

如果在某次响应里直接 regex 到 `flag{...}`/`ctf{...}`/`nssctf{...}` 之类:

```python
result.fact_description = (
    f"Auto-probe found a flag directly while probing {endpoint} "
    f"parameter {parameter}. Payload {case.raw_value} returned {flag}."
)
result.complete_description = "The challenge flag was directly present in a scoped response."
return
```

调度器拿到 `PreflightResult` 之后会一鼓作气走 `create_intent → conclude → complete` 三连,**整道题没调 LLM 一次**。这种快通道对部分题确实有用,而且省的不是一点 token——本地 25 秒搞定的事别再开 30 万 token 的 reasoning。

---

## 8. 三类任务的执行骨架

`tasks/{bootstrap,reason,explore,common}.py`。这三类任务都共用一段流水线,差别在 prompt 模板和写图动作。

### 8.1 共用骨架

```mermaid
flowchart TD
    K0[run_*_task] --> K1[HeartbeatLease.start<br/>独立线程, 每 interval 秒发心跳]
    K1 --> K2[ContainerManager.acquire_container]
    K2 --> K3[run_healthcheck<br/>跑模型 ping]
    K3 --> K3a{exit != 0 ?}
    K3a -- 是 --> Bad1[return unhealthy]
    K3a -- 否 --> K4[load_prompt + render_prompt]
    K4 --> K5[write_graph_snapshot_reference<br/>YAML 写到容器内文件<br/>prompt 里只放路径]
    K5 --> K6[driver.build_execute(worker, prompt, session)]
    K6 --> K7[run_worker_process<br/>docker exec timeout<br/>extra_env=<br/>FRANK1Q22_RESULT_FILE / INTENT_DIR]
    K7 --> K8{cancelled / heartbeat_lost ?}
    K8 -- 是 --> Bad2[return cancelled / failed]
    K8 -- 否 --> K9{超时?}
    K9 -- 是 --> FB[_try_conclude_fallback<br/>用更短的 conclude prompt<br/>复用 session 再跑一次]
    K9 -- 否 --> K10[read_result_file<br/>失败则 driver.extract_response_text]
    K10 --> K11[parse_json_output<br/>extract_json_object]
    K11 --> K12[validate_*_payload]
    K12 --> K13[CairnClient 写图]
    K13 --> K14[lease.stop · release_container]
```

里头有几个工程细节挺值得说:

- **图的 YAML 不直接放进 prompt**。`write_graph_snapshot_reference` 把它写到 `/tmp/frank1q22-prompts/<phase>-<uuid>/graph.yaml`,prompt 里只给一段"去读这个文件"的指引。token 省得过分。
- **每个任务有自己的 intent workspace**:`/tmp/frank1q22-workspace/intent-<id>/`。同一容器里多个并发 explore 不会互相覆盖 payload。
- **结果走文件不走 stdout**。worker 把最终 JSON 写到 `$FRANK1Q22_RESULT_FILE`,Dispatcher 用 `cat` 读出来。stdout 里再多 reasoning 也无所谓。

### 8.2 bootstrap:把 attack_path 链成图

bootstrap 的 prompt 要求 LLM 在解出题之后给一条 4–8 步的攻击路径(每步一个 title + description)。看起来只是文字,代码却把它**链式 conclude 成多个 Fact**:第 1 步 conclude 当前 intent → 拿到 fact_id → 第 2 步 `create_intent(from=[fact_id])` → conclude → ...

```575:635:frank1q22/src/frank1q22/dispatcher/tasks/bootstrap.py
def _write_remaining_bootstrap_path(
    client: CairnClient,
    project_id: str,
    previous_fact_id: str,
    worker_name: str,
    step_descriptions: list[str],
    *,
    source: str,
) -> str:
    current_fact_id = previous_fact_id
    for index, description in enumerate(step_descriptions, start=2):
        create = client.create_intent(
            project_id,
            [current_fact_id],
            f"攻击路径步骤 {index}",
            worker_name,
        )
        ...
        conclude = write_conclude_result_with_fact_id(
            client,
            project_id,
            intent_id,
            worker_name,
            description,
            source=f"{source}_attack_path",
            phase_ms=0,
        )
        if conclude.status != "success" or conclude.fact_id is None:
            return current_fact_id
        current_fact_id = conclude.fact_id
    return current_fact_id
```

结果就是:整条 exploit chain 在图上是一条完整的因果链,而不是一段写在某个 Fact description 里的 markdown 文本。要复盘?直接看图。

### 8.3 reason:`plan` 被持久化

reason 的 prompt 允许 LLM 在 JSON 里多带一个可选字段 `plan`,大致是"我现在的整体策略是 xxx"。每次 reason 跑完,代码会拿这段文本和最近一条 plan marker hint 比对,变了才写,没变就不写——这样图上不会被同样的策略刷屏。

```mermaid
flowchart TD
    R0[reason 完成 → payload] --> R1{data.plan 非空?}
    R1 -- 否 --> R2[正常处理 intents / complete]
    R1 -- 是 --> R3[找最近一条 [plan:v1] hint]
    R3 -- 内容相同 --> R2
    R3 -- 内容不同 --> R4[create_hint([plan:v1] xxx,<br/>creator=dispatcher.planner)]
```

意义不大但很有用——下一轮 reason 能从 hints 里看到自己上次想干什么,跨轮记忆有了图上的载体,不依赖会话上下文。

### 8.4 explore:超时也能 conclude

LLM 跑超时不一定是没想出来,常常是话太多没收尾。`_try_conclude_fallback` 直接复用同一个 session,跑一个更短的 prompt(`explore_conclude.md`),只问一件事:**把你刚才在想什么用 JSON 总结出来**。

```mermaid
flowchart TD
    A[execute prompt<br/>超时 / JSON 解析失败] --> B{driver.supports_conclude<br/>且 session 非空?}
    B -- 否 --> Fail[failed]
    B -- 是 --> C[ensure_phase_container<br/>容器还在]
    C --> D[渲染 explore_conclude.md]
    D --> E[claude -r SESSION<br/>codex exec resume SESSION]
    E --> F[validate_explore_payload]
    F --> G[write_conclude_result]
```

对应到 driver 层:claudecode 用 `SeedSessionDriver`(预生成 UUID 作为 `--session-id`),codex 用 `RegexSessionDriver`(从 stderr 抓 `session id: xxx`)。两种风格,一个接口。

---

## 9. 沙箱与执行底座

`runtime/{containers,process,heartbeat,cancellation}.py`,这块写得比较克制,但有几处属于"踩过坑才能写出来"的东西。

### 9.1 共享容器 vs per-task 容器

```mermaid
flowchart TD
    A[acquire_container] --> B{mode}
    B -- local --> C[LocalManagedProcess<br/>cwd=.cyberagent/workspaces/proj_xxx]
    B -- docker --> D{per_task ?}
    D -- 否 --> E[ensure_running(project_id)<br/>同 project 共享, 长期复用]
    D -- 是 --> F[_create_task_container<br/>frank1q22-task-{project}-{task_id}<br/>结束 remove]
    E --> G[cap_add NET_RAW/NET_ADMIN<br/>network_mode=host<br/>可选 cap_drop · security_opt<br/>· read_only · mem_limit · pids_limit]
    F --> G
```

per-task 模式更安全(每个任务一个一次性容器),但代价是不能跨任务保留文件状态——这套设计有意把"持久化"丢给图,容器本身可以是 ephemeral 的。

### 9.2 怎么 kill 一个 docker exec

`docker stop` 是停容器,不是停 exec。这里走的是另一条路:`exec_inspect` 拿到 pid,再 `container.exec_run(["kill", "-KILL", str(pid)])`,而且 fallback 了三种 shell 路径(`kill`, `/bin/sh -lc kill ...`, `sh -lc kill ...`)。如果你写过类似的代码就知道,这里能踩的坑不少。

外加一层保险:在 `run_worker_process` 里把命令包了一层 GNU `timeout`:

```python
argv.extend(["timeout", "-k", f"{kill_after_seconds}s", f"{timeout_seconds}s"])
argv.extend(command)
```

容器内 timeout + Python 端 communicate timeout,双保险。

### 9.3 心跳:有宽限,有硬死

```mermaid
sequenceDiagram
    participant T as Task 线程
    participant HB as HeartbeatLease 线程
    participant P as ManagedProcess
    participant S as Server

    T->>P: process.start()
    T->>HB: attach_process(P)
    loop 每 interval 秒
        HB->>S: POST heartbeat
        alt 403 / 409 (被踢)
            HB->>P: kill() 立刻
        else 网络抖动
            HB->>HB: elapsed 小于 max(interval, 2*interval) ?<br/>继续重试, 不杀
        end
    end
    T->>P: communicate(timeout)
```

`HEARTBEAT_FAILURE_GRACE_MULTIPLIER=2` 这一行就是分水岭。短暂网络抖动允许重试;但拿到 server 返回 403/409 立刻杀掉 worker——因为这意味着 server 已经把你从 claim 里踢出去了,继续跑只会浪费 API 配额。

### 9.4 多个 LLM CLI 的多态

```mermaid
classDiagram
    class WorkerDriver {
      +build_healthcheck(worker)
      +build_execute(worker, prompt, session) DriverResult
      +build_conclude(worker, prompt, session)
      +extract_session(session, stdout, stderr)
      +extract_response_text(stdout, stderr)
    }
    class SeedSessionDriver {
      +prepare_session() = uuid4
    }
    class RegexSessionDriver {
      +extract_session() = stderr 正则
    }
    class ClaudeCodeDriver
    class CodexDriver
    class PiDriver
    class MockDriver
    WorkerDriver <|-- SeedSessionDriver
    WorkerDriver <|-- RegexSessionDriver
    SeedSessionDriver <|-- ClaudeCodeDriver
    RegexSessionDriver <|-- CodexDriver
    WorkerDriver <|-- PiDriver
    WorkerDriver <|-- MockDriver
```

换一家 LLM CLI 大概 50 行 adapter 就够了,核心也就 `build_healthcheck` / `build_execute` / `build_conclude` 三个方法。Mock driver 用来跑单测和场景仿真,搭配 `config.py` 里的 `MOCK_ALLOWED_OUTCOMES` 概率配置,可以在 CI 里把整条 dispatcher 调度链路压一遍而完全不调 LLM。

### 9.5 容器里跑的不是空盒子

看一眼 `container/Dockerfile` 就知道 worker 容器装的不轻:`kali-linux-headless` 全家桶 + `pwntools` + `dirsearch` + `katana/nuclei/dalfox/cloudfox/kerbrute` + `PayloadsAllTheThings/InternalAllTheThings/HackTricks` 直接 clone 进来。加上 `@openai/codex`, `@anthropic-ai/claude-code`, `@mariozechner/pi-coding-agent` 三套 LLM CLI,镜像几个 G 起步。

`container/AGENTS.md` 这份文档很关键,它就是 worker 看到的"系统提示词",规定了 workspace 怎么用、artifacts 怎么写、最终 JSON 必须落到 `$FRANK1Q22_RESULT_FILE`。

---

## 10. 聚焦图上下文:explore 不需要全图

`graph_context.py` 是个小亮点。explore 任务只盯一条 intent,根本不需要全图。这个文件做的事就是:

```mermaid
flowchart TD
    A[explore 派发前] --> B{"facts <= context_max_facts ?"}
    B -- 是 --> C[直接用 server 的完整 YAML]
    B -- 否 --> D[必选: origin + goal<br/>+ intent 因果上溯<br/>+ 所有 open intent 的 frontier]
    D --> E[剩余预算 = max_facts - 必选数]
    E --> F[按 id 数字降序填 recent_facts 条]
    F --> G[渲染 YAML, 同时塞一个<br/>note: focused view, 8/80 facts]
```

reason 任务保留全图(它要做全局规划),explore 任务走这个聚焦视图。两种任务对上下文需求完全不一样,代码就用不一样的方式喂——这才是"上下文工程"该有的颗粒度。

---

## 11. 跑一遍完整流程(SQLi 题为例)

把前面所有东西串起来看一遍。假设题面是个有 union-based 注入的 PHP 站点。

```mermaid
sequenceDiagram
    autonumber
    participant U as User
    participant S as Server
    participant D as Dispatcher
    participant W as Worker(LLM)
    participant C as Container

    U->>S: POST /projects (origin=http://x:8080/?id=1, goal=拿 flag)
    S->>S: 写 facts[origin, goal]; status=active
    Note over D: 3s tick
    D->>S: GET /projects
    D->>D: _is_initial_project = true

    rect rgba(220,235,255,0.7)
        Note over D: Preflight 阶段
        D->>D: ClassifyPlugin → 走 HTTP 留给 web_probe
        D->>D: WebProbePlugin: 跑 12 ProbeCase
        D->>S: create_hint × N (surface · debug_sink · strategy_queue)
        alt 直接命中 flag
            D->>S: create_intent + conclude + complete
            S-->>U: status=completed
            Note over D,S: 不调 LLM
        else 拿到信号但没出 flag
            D->>S: create_intent(bootstrap)
            D->>S: heartbeat (claim)
        end
    end

    rect rgba(255,240,225,0.8)
        Note over D,W: bootstrap 阶段
        D->>C: docker exec(claude --session-id ... bootstrap.md)
        loop 每 3s
            D->>S: heartbeat 续约
        end
        C->>W: 模型读图, 跑 sqlmap/curl, 写 exploit 脚本
        W-->>C: 写 result.json
        D->>C: cat result.json
        D->>S: conclude(intent → fact: 通过 quote_breakout_union 取出 flag)
        D->>S: create_intent + conclude × M (attack_path 多步)
        D->>S: complete(from=[最后 fact])
    end

    S-->>U: status=completed; 图上一条完整 exploit chain
```

整张图就是 dispatch 决策树 + 三类任务 + 容器 + 心跳 + 协议层的合奏,挨个对照前面几节就能看明白每一格在干什么。

---

## 12. 一些值得偷的小设计

随手列几个不展开了,看代码会比看我描述更直接:

- **`extract_reason_plan` 永不抛异常**:解析 LLM 输出最怕一处错全盘垮,这种 `try { ... } except { return None }` 看起来丑,但语义清晰——plan 是 nice-to-have,挂了就当没有。
- **`conclude` 幂等**:server 端发现这个 intent 已经被 conclude 过,直接返回原来那个 fact。这一行能省掉非常多重试逻辑。
- **`stopped` 是硬停止**:server 直接 `UPDATE intents SET worker=NULL` + 清 reason lease,不等 worker 来调释放。这避免了"软停止后还没人来释放,锁卡半天"。
- **`worker_history` 这件事**:`docs/specs/server-protocol.md` 里专门标了"已知问题"——切到 stopped 后看不到上一个 worker 是谁。坦白承认 trade-off,而不是粉饰,挺好。
- **dotenv 直接在 config 加载时读**:`load_dotenv(dotenv_path=path.parent / ".env", encoding="utf-8-sig")`。`utf-8-sig` 这种细节,Windows 用户改 `.env` 不会被 BOM 坑。

---

## 13. 收尾

我读这套代码的时候有个反复出现的感觉:**它把很多"LLM Agent 框架"喜欢吹的东西,改写成了能 grep 出来的小函数**。

- "Agent 自我反思" → reason 任务 + `_reason_trigger` 增量触发。
- "记忆" → Fact 图 + plan marker hint。
- "工具调用" → 容器里随便跑啥,只要最后把 JSON 写到 `$FRANK1Q22_RESULT_FILE`。
- "Planner-Executor" → reason 写 intent,explore 跑 intent,worker 黑名单负责异常熔断。
- "Tool routing" → 信号 → 策略族 映射表 + Preflight。

整个项目最值得带走的不是哪一行代码,是这个还原。当一个看起来神秘的范式被拆成"图协议 + 黑板 + 一堆小调度规则"之后,后续无论是想换 LLM、加题型、做评测、上线产品,都有非常具体的下刀的地方。

至于要不要去复现:如果你写过爬虫调度、任务队列、CI 编排,这套你看着会很亲切;如果你写过 Agent 框架,大概率会拿走它的"图协议"这一条;如果你做 CTF 训练,把 Preflight 那一节抽出来就能用。

---

## 附:一些可直接对照的位置

| 你想看 | 路径 |
|---|---|
| 协议规范 | `docs/specs/server-protocol.md` |
| Dispatcher 主循环 | `frank1q22/src/frank1q22/dispatcher/scheduler/loop.py` |
| 三类任务 | `frank1q22/src/frank1q22/dispatcher/tasks/{bootstrap,reason,explore,common}.py` |
| Preflight | `frank1q22/src/frank1q22/dispatcher/ctf/{classify,preflight,web_probe}.py` |
| 容器/进程/心跳 | `frank1q22/src/frank1q22/dispatcher/runtime/{containers,process,heartbeat,cancellation}.py` |
| Server API | `frank1q22/src/frank1q22/server/{app,db,services,models}.py` 和 `routers/*` |
| LLM CLI 适配 | `frank1q22/src/frank1q22/dispatcher/workers/adapters/*` |
| Worker 系统提示 | `container/AGENTS.md` |
| Worker 镜像 | `container/Dockerfile` |
| 调度配置 | `dispatch.yaml` |

