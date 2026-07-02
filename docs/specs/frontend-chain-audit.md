# 前端链路展示 · 体检与修复清单

对 `frank1q22/src/frank1q22/server/static/index.html`（图/时间线/回放/导出）及其数据源
`routers/export.py`、`services.py` 的一次严谨性体检，聚焦"一道题被打穿的完整链路"能否被
准确、无歧义地展示。下表为发现的问题与本轮修复。

## 结论

- 展示丰富度：图 + 时间线 + 回放 + 血缘高亮 + YAML/timeline 导出 + 完成卡片，超过一般实现。
- 主要欠账集中在：事件排序精度、flag/完成语义、reopen 链路可见性、超边渲染。均已在本轮修复。

## 问题与修复

| 级别 | 问题 | 根因 | 修复 |
|---|---|---|---|
| P0-1 | 同秒事件顺序不可靠；时间线视图与导出 timeline 可能给出不同顺序 | `utcnow()` 仅秒级；导出端只按 `(timestamp, 插入序)` 排，无因果拓扑 | `utcnow()` 升毫秒；`export.py` 引入与前端一致的同秒因果拓扑排序（Kahn） |
| P0-2 | 描述里引用的假/被否 flag 被当成已验证 flag 顶显 | `extractFlag` 只做正则、不看来源 | 新增 `verifiedFlagForFact` / `factFlagStatus`，仅 `verified=true` 或 `type=flag` 才判为已验证，否则标"疑似 Flag（未验证）" |
| P1-3 | reopen 后链路"失忆"，看不到"曾完成又被打回" | 前端不识别 `external_feedback` intent；无 reopen 计数 | 新增 `isExternalFeedbackIntent`/`reopenCount`；时间线新增"打回"事件类型；头部"曾被打回 N"徽章；导出 timeline 输出 `PROJECT REOPENED` |
| P1-4 | 超边（多源 intent）被拆成 N 条同标签独立边，丢"联合"语义 | 每个源各画一条边、各带完整标签 | 联合边共享青色 + 空心圆起点标记，标签只标一次并加"（联合 fx+fy）"；边 id 不变，血缘高亮/定位不受影响 |
| P2 | 完成卡片只取一条证据 fact，且未完成也可能显示；running 事件随心跳漂移 | `completionFactRecord` 取 `from` 首条 + `facts[last]` 兜底；running 事件用 `last_heartbeat_at` 当时间戳 | `completionFactRecords` 列全部证据、优先已验证；去掉"数组最后一条"兜底；running 事件锚定 `created_at`，心跳信息仅进 meta |
| P3 | `readableFactDescription`/`readableIntentDescription` 硬编码逐词中英替换，过拟合旧题、对新题产出半吊子 Chinglish | 词表针对特定历史题面写死 | 仅保留结构化固定标签的归一化（Verified flag/Evidence/Artifacts/Goal is satisfied because），其余自由文本原样展示 |

## 改动文件

- `frank1q22/src/frank1q22/server/services.py`：`utcnow()` 毫秒化。
- `frank1q22/src/frank1q22/server/routers/export.py`：timeline 因果拓扑排序 + `external_feedback` 区分。
- `frank1q22/src/frank1q22/server/static/index.html`：flag 语义、reopen 可视化、超边合并、完成卡片、running 锚定。
- `frank1q22/tests/test_export_timeline.py`：新增导出排序单测。

## 验证

- `pytest frank1q22/tests`：46 passed（含新增 4 条排序单测）。
- 端到端：本地起 server 造项目（超边完成 + 假 flag + reopen），断言毫秒时间戳、`external_feedback`、
  reopen 复活、f2 未验证 / f3 已验证均通过；导出 timeline 含 `PROJECT REOPENED`。
- 截图确认：假 flag 显示"疑似 Flag"、真 flag"已验证 Flag"、头部"曾被打回 1"；超边完成以青色空心圆边汇聚目标。

## 兼容性

- 毫秒时间戳与历史秒级字符串在 `julianday()` 与 `datetime.fromisoformat()` 下均可正确比较，超时清理不受影响。
- 边 id、事件 id 结构未变，血缘高亮、居中、回放逻辑保持兼容。

---

# 架构健壮性与暴露面加强（第二轮）

针对"当前架构还能处理什么"的盘点，落地 5 项工程健壮性/可验证性/暴露面改进。全部向后兼容，默认行为不变。

| 级别 | 项 | 做法 | 文件 |
|---|---|---|---|
| P0 | SQLite 并发写可能 `database is locked` | `get_conn` 加 `PRAGMA busy_timeout=5000` + `connect(timeout=5.0)`，写冲突改为等待重试 | `server/db.py` |
| P0 | 协议层零端到端测试 | 新增 `TestClient` 集成测试：完整生命周期、403/409、stopped、goal 非源、ETag/304、token 鉴权、/health | `tests/test_server_api.py` + `pyproject.toml` dev 依赖 pytest/httpx |
| P0 | HTTP API 无鉴权/无 CORS | `ApiTokenMiddleware`（`FRANK1Q22_API_TOKEN` 驱动，默认关闭；`/`、`/static`、`/health` 豁免，`hmac.compare_digest` 常量时间比对）；`FRANK1Q22_CORS_ORIGINS` 可选 CORS；dispatcher `CairnClient` 与前端 `api()/fetchText` 自动带 Bearer | `server/app.py`、`dispatcher/protocol/client.py`、前端 `index.html`（本地偏好新增 API 令牌） |
| P1 | 前端 5s 全量轮询 | `GET /projects/{id}` 返回内容寻址 ETag；前端条件请求，304 时跳过重渲染（open 时强制全量避免 this.project 为空） | `server/routers/projects.py`、前端 `loadProject`/轮询 |
| P1 | 有 trace 无度量 | 新增 `cyberagent trace-report` CLI：聚合 JSONL 为 outcome/task_type/worker 计数 + 时长 p50/p95/max，支持 `--project` 过滤，容错跳过坏行 | `cli.py` |
| P1 | 无健康探针 | 新增 `GET /health`（含 DB `SELECT 1`，失败返回 503） | `server/app.py` |

## 验证（第二轮）

- `pytest frank1q22/tests`：**54 passed**（新增 8 条 API 集成测试）。
- 端到端（本地起带 token 的 server）：`/health`=200；无 token 访问 `/projects`=401；带 token=200；ETag 首次 200、`If-None-Match` 命中=304；`trace-report` 正确聚合并跳过坏行、`--project` 过滤生效。均已实测回显。
- lint 无错；临时验证产物与 server 已清理。

## 新增环境变量

| 变量 | 作用 | 默认 |
|---|---|---|
| `FRANK1Q22_API_TOKEN` | 设置后 API 路由要求 Bearer/X-API-Token；dispatcher 同变量自动带上；SSE 走 `?token=` 回退 | 空（不鉴权，向后兼容） |
| `FRANK1Q22_CORS_ORIGINS` | 逗号分隔的 CORS 允许来源 | 空（同源） |

---

# 实时推送（SSE，第三轮）

在 ETag/304 基础上进一步做服务端推送，替代纯轮询。

| 项 | 做法 | 文件 |
|---|---|---|
| 后端 SSE | 新增 `GET /projects/{id}/events`：async 生成器每 2s 计算项目"结构指纹"（status/reason 存在/facts/intents/concluded/claimed-open/hints 计数），仅在指纹变化时推 `change` 事件；心跳时间戳变动不计入，空闲项目静默；项目消失推 `deleted` 后结束 | `server/routers/events.py` |
| 鉴权兼容 | EventSource 无法设置头，中间件 `_extract_request_token` 增加 `?token=` 查询参数回退（仅作 SSE 回退，其他仍用头） | `server/app.py` |
| 前端订阅 | `openProject` 时 `subscribeProjectEvents`（带 token query）；`change` 触发条件刷新，`deleted` 回列表；`backToList` 关闭流；EventSource 不可用时静默回退到既有轮询 | 前端 `index.html` |

## 验证（第三轮）

- `pytest frank1q22/tests`：**57 passed**（新增 3 条 SSE 测试，直接驱动 async 生成器 + fake Request，规避 TestClient 单 portal 死锁）。
- 端到端：本地起服务订阅事件流，开流即收 `change`（基线），随后造 intent 再收 `change`，实测 `events: ['change','change'] SSE_OK`。
- lint 无错；临时验证产物与 server 已清理。

## 说明：per-intent racing 未实现（需决策）

`best_of_n` 目前只做"top-N 里随机选一个 worker"的负载分摊，不是真正赛跑。真正的
per-intent racing 与协议的"单一 claim"模型（`intent.worker` 单一持有者、他人 heartbeat/
conclude 返回 409）冲突，存在两条路线：**A. 本地赛跑**（dispatcher 单 claim、本地并发 N 个
worker 进程，首个完成者用该 claim conclude、其余取消——不改协议，代价是单 intent N× 算力）；
**B. 协议级赛跑**（新增并发 claim / racer 列表字段——改 server-protocol.md、DB 与语义）。
此为需用户拍板的设计分叉，未擅自实现。
