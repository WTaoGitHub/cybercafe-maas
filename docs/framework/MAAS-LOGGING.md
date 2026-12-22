# E18 · MaaS 内部统一诊断日志

2026-12-22 · [Issue #156](https://github.com/WTaoGitHub/cybercafe-maas/issues/156) · **已确认范围，详细设计待评审。未实现、未部署，未调整排期。** 现状依据仓库 `f461e1d3` 和已归档的环境验收。下文的模块、字段、命令、参数和验收数字都是拟议方案。

**运维拿到 MaaS 响应头中的 `X-Request-ID`，应能查出这次请求最后走到了哪一步、哪一步失败、哪些结论还缺证据。** 异步请求也可从任务号反查多次提交和执行尝试。复用现有 Python 进程、标准库 `logging` 和容器日志，不增加常驻服务、日志表、网络端口或客户接口。

[事件与字段](#3-事件契约) · [日志保护](#5-输出脱敏与资源限制) · [排障示例](#6-只读排障工具) · [实施计划](#7-实施计划) · [验收与回退](#8-验收与回退)

## 1. 先看一个容易误判的请求

[12 月 22 日客户入口复测](../../results/qwen4-output-20261222/KC.md)中，客户在 30.186 秒收到 502，MaaS 在 201.05 秒完成同一次 Chat 生成并保存收据。另一次 Chat 已返回 200，流中途断开，MaaS 无法确认推理结束，记录 `UNKNOWN`，没有成功收据。两次都要保留各层各自的事实。

| 运维要问什么 | 由谁回答 | 不能据此推出什么 |
|---|---|---|
| 请求是否进入 MaaS，应用发送了什么 | API 记录入口、响应头状态、最后一次响应发送或异常 | 应用发送返回不能证明客户收到了结果，查无记录也不能证明请求没来 |
| 是否允许派发，何时开始调用 GPUStack | 额度决策、派发事务和 HTTP 客户端调用起点 | 获得额度不保证事务提交，发起调用不保证 GPUStack 收到 |
| 是否收到了有效终态 | Chat、Responses、OCR 各自的校验逻辑 | HTTP 200、首段正文、连接关闭均不能单独证明成功 |
| 是否写入结果和收据 | 原业务事务的实际更新结果和提交确认 | MaaS 的收据不能证明下游已扣费。提交未确认时不能断言未写入 |

### 取舍依据

- [原始设计](DESIGN.md#L123)已要求按请求、任务和尝试关联。[1,562 笔实测](../../results/qwen4-lan-20261216/README.md#对账)验证了现有同步关联方法。[异步提交](../../maas_platform/api.py#L209)目前返回任务号，[执行器](../../maas_platform/worker.py#L99)按任务号工作，缺少将请求号和任务号一起保存的诊断事件。
- [通用 503](../api/README.md#同步推理的-429-和-503)可能出现在派发前或保存结果时。[异常处理](../../maas_platform/api.py#L130)只记请求号。补充失败阶段和提交结果能缩小排查范围。只打开访问日志无法补全这些信息。
- 当前[一套 MaaS 共用一个任务库](../../deploy/maas/MODEL-ONBOARDING.md#长期架构决策)。[控制平面清单](../../deploy/maas/control-plane/README.md)记录了多个独立进程，[装机预检](../../deploy/maas/NEW-PC-ROLLOUT.md#执行阶段与验收门槛)为 8 逻辑 CPU、约 15 GiB 内存。这些数据不代表当前余量。尚无生产日志量、日常排障工时或集中检索收益的实测数据，先用按需读取和有界轮转。
- [GPUStack 2.2.3 的原生网关和实例日志](../../results/ovisocr3/20261218-cold-start/REPORT.md)可供独立核对。遵守 [E8 交互边界](ENHANCEMENTS.md#e8-231-interaction-boundary)，不新增请求头、worker 回调、私有状态读取、引擎直连或网关改写。KC、KeyCompute 的日志不纳入采集。上游或下游未提供统一标识时，按时间得到的匹配只能标为候选。

### 覆盖范围

首批覆盖 `maas-core` 的 API、异步执行器和容量观察器。API 覆盖 Chat、兼容 Chat、Responses、任务和快捷 OCR。查询、文件、用量、模型和运维接口只记通用 HTTP 摘要，取消任务额外记状态变更。健康检查仅记失败。[恢复探针](../../maas_platform/cli.py#L44)由独立的 `resume` 命令运行，保持原输出。复用路径如产生诊断事件，应标记为探针，三个常驻容器的日志不保证包含它们。

采样、日报和副本调节进程可在验证首批效果后复用输出模块，首批不迁移其业务事件。保持[运维写前日志](../../deploy/maas/control-plane/stacks/maas-ops/README.md)、审计记录、[指标和告警文件](../../maas_platform/observe.py)、命令行标准输出各自的格式和留存规则。写前日志用于崩溃后核对操作是否已执行，不能随诊断日志轮转。

## 2. 模块与数据流

```text
MaaS API                      异步执行器                  容量观察器
请求、派发、结算、响应          领取、派发、完成、恢复        额度发布、告警变化
   │                              │                           │
   └──────────── 每个进程各自调用同一份诊断模块 ───────────────┘
                       字段校验 → 有界队列 → 单行 JSON
                                      ↓
                         本进程标准错误 → Docker 轮转
                                      ↓
                    运维按需读取时间窗 → 本地只读查询工具
```

| 拟新增位置 | 职责 | 边界 |
|---|---|---|
| `maas_platform/diagnostics.py` | 提供 `configure(role)`、`emit(event, …)`、`shutdown()`，统一事件白名单、级别、编码、丢失计数和输出 | 只依赖标准库与纯函数。禁止反向导入 API、任务服务、数据库或读取请求正文 |
| `maas_platform/http_diagnostics.py` | 观察 HTTP 开始、发送与断开，保存请求范围内的时间点和已知错误 | 没有鉴权、计量、状态判定或重试职责 |
| 现有 API、执行器、观察器与业务函数 | 在业务已经作出判断的位置提供字段，沿用 [`attempt_ref`](../../maas_platform/capacity_trace.py) | 不因日志额外查库、读文件、调用 GPUStack 或改变原函数的返回值 |
| `scripts/maas/log_trace.py` | 接收有界时间窗的日志流，按标识输出脱敏时间线和证据缺口 | 不持有服务密钥，不打开数据库、Docker 套接字或远程连接 |

### 请求上下文与进程隔离

1. HTTP 入口在请求范围内保存一个小对象，包含服务端生成的请求号、固定路由名、当前阶段、时间点和已确认的关联号。沿用 [`api.py`](../../maas_platform/api.py#L104) 的 `req_` 加 32 位小写十六进制格式，生成一次，响应头和错误体复用。保持原接口在异常路径上已有的响应头、状态码和正文行为。
2. 用显式参数把同一个对象传给同步派发、流式响应和提交逻辑。线程池调用只传所需引用，返回时合并结果。并发请求不共享可变上下文。请求结束即释放，不把请求、异常对象或正文放进输出队列。
3. 执行器从已领取的任务新建尝试上下文。异步请求可能早已返回，多个请求也可能复用同一任务，禁止把最后一次提交的请求号当作任务唯一来源。观察器独立记录预算代次，即一次额度快照的版本号。
4. 每个进程启动时初始化一次，导入模块不修改根日志器。嵌入式 `create_app()`、单元测试和 CLI 保留宿主日志所有权。进程退出有界清空队列，容器替换后产生新的进程标识。

## 3. 事件契约

每条事件独占一行 UTF-8 JSON。字段名和枚举用英文。除原容量事件已定义的可空字段外，缺少证据就省略字段，不能把缺失值填成 `0`、`false` 或 `SUCCEEDED`。新增可选字段兼容同版本，改名、改类型或改含义时升级 `v`。下表和后续事件表构成 v1 的允许字段集合，按事件分别校验。

| 字段 | 类型与来源 |
|---|---|
| `v, ts, level, role, event` | 必填。整数 `1`，UTC 毫秒时间，`INFO/WARNING/ERROR`，`api/executor/observer`，固定事件名 |
| `run, seq` | 必填。进程启动时随机生成的 16 位十六进制串、进程内从 1 递增的整数。按产生顺序编号，重启后分开排序。跨进程不可据此比较先后 |
| `request_id, task_id` | 分别为服务端请求号和库内 `task_` 加 32 位小写十六进制的任务号。只信任服务端生成或授权读取的值。入参路径里形似任务号的字符串不直接采用 |
| `attempt_ref, attempt` | 执行令牌的 SHA-256 小写十六进制摘要，固定 64 位。同步和异步复用同一算法。`attempt` 是异步领取序号，正整数，不能充当消耗的重试次数 |
| `route, model, stream, probe` | 路由用代码注册的固定模板或 `unmatched`。模型用校验后的内部逻辑名。后两项为布尔值。探针用 `probe=true` 区分，禁止捏造客户请求号或任务号 |
| `stage, code, timeout_phase` | 失败位置、已登记错误码和[现有超时阶段](SYNC-INFERENCE-TIMEOUT.md)。未知异常统一归入 `internal`，不插入异常文本。超时阶段仅允许 `connect/first_output/idle/total` |
| `commit, receipt` | `commit` 为 `ack/no_change/unconfirmed`，分别表示提交已确认、此次无变更、未确认。`receipt` 为 `written/not_written/unknown`，仅描述本次操作是否写入最终收据，禁止用其断言历史收据不存在 |
| `*_ms` | 非负整数毫秒。除 `task_age_ms` 用同一数据库时钟，其余均用同一进程的单调时钟，不受系统时间校准影响。禁止跨进程相减 |

`stage` 选用 `receive/auth/validate/prepare/admission/queue/dispatch/upstream/decode/persist/respond/recover/internal`。进入高风险操作前更新阶段，首次失败立即冻结。若后续清理或提交也失败，各记对应阶段，不用最后发生的错误覆盖原故障。鉴权拒绝、校验拒绝、正常完成和额度变化用 INFO，超时、断连、未确认执行及观察告警用 WARNING，内部异常、写入失败用 ERROR。正常路径不按请求抽样，不逐字、逐帧、逐页或逐次心跳打印。

请求开始时仅有固定路径的推理和提交端点可按白名单识别。未匹配的路径、方法名和非法模型名都归入固定类别。通过鉴权的任务详情与取消处理可从已读取的任务行取得 `task_id`，写入 `request_ended`。异步未领取时没有尝试号，领取后每条尝试事件都带 `task_id + attempt_ref`。同步客户请求通过准入后同时带 `request_id + attempt_ref`。

### 关联关系

```text
同步    request_id ──────────→ attempt_ref ──→ 上游观测、同步写入
异步    多个 request_id ────→ 一个 task_id ──→ 零至多个 attempt_ref
额度    generation + pool ──→ 同一预算下的多个派发决定
```

一个请求可能在授权前失败，此时没有尝试号。额度代次和时间都不能代替请求号。`X-Request-ID` 的请求头与返回头含义不同，[快捷 OCR](../api/CONSUMER-OCR.md#L47) 可把客户传号用作备用幂等键。保留原查找顺序和指纹规则，替换[当前明文输出](../../maas_platform/api.py#L221)。首版以返回的服务端请求号关联任务。请求体 `request_id` 仅记 `consumer_id_present` 布尔值。原先依赖客户号明文搜索的运维流程须在切换前迁移，并同步更新快捷入口说明。客户接口字段保持不变。

### 事件与触发点

| 事件 | 发生条件和专有字段 |
|---|---|
| `request_started` | HTTP 请求进入应用，给出 `request_id` 和白名单 `method`。尚未匹配路由时不记录原路径。推理和任务提交记开始，普通查询只记结束 |
| `request_ended` | 一个 HTTP 请求最多一条。含 `request_id/method/route`、已观察到的 `http_status`、`send_state`、`disconnect_seen`、`request_ms` 及已知失败信息。不得推断客户收到的字节或 HTTP 状态 |
| `task_submitted` | `service.submit` 正常返回后、构造响应前，记录 `request_id/task_id/created` 和当时的 `task_state`。`created=false` 表示同一幂等键命中了旧任务，不重记执行或收据 |
| `capacity_published` | [观察器发布](../../maas_platform/capacity_observe.py#L271)确认。保留 `generation/observed_at/detected_at/commit_ack_at/global/pools` 和原有秒单位、各池数量字段 |
| `capacity_admission` | [准入决定](../../maas_platform/capacity_admission.py#L210)保留 `gate/decision/decision_at/generation/pool`、占用与上限数组、等待数和原关联字段。门控点为 `sync/async_claim/async_dispatch`。原有可空字段保持可空。事务内决策不写 `commit=ack` |
| `task_claimed / task_deferred / task_cancel_updated / task_recovered` | 领取、发送前归还、处理取消、租约恢复的事务退出后。记录可证明的 `task_state/attempt_state/backend_state` 和原因。取消事件只表示已处理请求，`CANCEL_REQUESTED` 仍可能在运行 |
| `capacity_transport` | 紧邻 [同步](../../maas_platform/sync_ingress.py#L302)或[异步](../../maas_platform/ocr_connector.py#L168) HTTP 调用前，保留 `gate/attempt_ref/start_at` 和原秒单位，增加已有请求号或任务号。无动态额度配置时也记录调用起点，不伪造额度事件 |
| `upstream_ended` | 一次调用完成、被拒绝或中止时汇总。含 `upstream_status`、`terminal`、`reason`、可用耗时和错误码。`terminal` 区分 `chat_done/response_completed/response_incomplete/response_failed/nonstream_validated/http_rejected/unconfirmed`，按已校验事实赋值 |
| `sync_settled / task_settled` | 从原业务事务取得 `commit/receipt`。同步另记 `sync_state/outcome`，异步分别记任务、尝试和后端活动状态。事件名表示一次结算操作结束，未确认和无变更也要明确标注 |
| `batch_summary` | 恢复或过期处理有变更时，记 `kind=recover/expire_sync/expire_queued`、受影响行数 `count` 和未逐条输出的行数 `omitted`，均为非负整数。实际提交前不宣告完成 |
| `operation_failed` | 未被上述事件解释的异常、任务提交未确认、流收尾异常等。记录具体阶段和固定 `code`。同一异常不在每层重复打印 |
| `alert_open / alert_resolved / process_started / process_stopped / log_dropped` | 告警只记变化，进程只记生命周期和输出版本。丢失摘要仅附固定 `reason` 和正整数 `count`，禁止回显被丢弃的内容 |

[容量日志](DYNAMIC-CONCURRENCY-IMPLEMENTATION.md#降额验收的逐笔取证2026-12-01)保留原字段含义，包括 `global_async/pool_total/pool_async/pool_sync_waiting/project_total`。容量发布事件的 `global` 是对象，准入事件的 `global` 是二元数组，按事件名分开验证。其他进程错误、额度变化和现有执行器运行日志逐条登记固定事件与允许字段。未登记内容禁止自动透传。

## 4. 各路径如何记录

### 4.1 HTTP 与流式响应

ASGI 是应用和 Python HTTP 服务器交换请求与响应消息的接口。给 [`create_app`](../../maas_platform/api.py#L72) 使用的 FastAPI 应用加一层最外侧的 ASGI 观察逻辑，可用薄子类包装 `super().__call__`，保留 `.state/.routes/.openapi()` 和生命周期。现有 `call_next` 返回时正文可能还在发送，不能在此时结束计时。

- 仅处理 HTTP。原请求 ID 中间件复用入口生成的 ID，保留缓存控制。被动包装原 `receive/send`，只看消息类型、状态、`more_body` 和时间。绝不主动多读一次、缓存响应、修改正文或改变取消传播。
- `http.response.start` 的 `send` 返回后记应用状态码。`send_state` 从 `not_started` 到 `headers`，最后一个正文消息的 `send` 正常返回后为 `body_returned`。发送抛错为 `send_failed`，中途取消且未发完为 `cancelled`。最后一次发送已返回后发生的内部异常另记，禁止倒推客户断开。
- 仅在最后一段返回前实际观察到外层 `http.disconnect` 或明确的断连异常时设置 `disconnect_seen=true`。未观察到不证明连接正常，取消、超时、缺终帧也不能直接归因客户。请求退出的 `finally` 只发一次摘要，不吞业务异常。
- [请求大小限制](../../maas_platform/limits.py#L18)直接返回 413，校验失败走 422，鉴权失败可能没有模型。各处理点只补充错误码和阶段，不解析响应正文。通用异常处理器可能已发送 503 又向上抛出异常，仍按实际发送记录。入口代理在请求到应用前拒绝的流量不在记录范围。

### 4.2 同步派发和收尾

1. [`SyncIngress`](../../maas_platform/sync_ingress.py) 在校验、准备输入、等待准入、调用 GPUStack、校验输出、保存结果的实际位置更新阶段。准入成功返回后绑定 `attempt_ref`。若在调用前失败，保留原始阶段，不能补造 `capacity_transport`。
2. 非流式调用在读完并校验响应后记录上游观测，仍由 `_infer` 的 `finally` 完成结算。开流失败走 `_open_stream` 的清理路径。已开流时由现有解析器汇总终态，不另起读取者。
3. [流式 Chat](../../maas_platform/chat_stream.py#L129) 必须先收到合法的 `stop/length` 再收到 `[DONE]`。[Responses](../../maas_platform/responses_stream.py#L20) 按同一响应的已验证终态事件记录，单独 `[DONE]` 不算完成。`response.incomplete` 的计量取决于[已有模型和截断规则](../../maas_platform/responses_connector.py#L230)，不在日志层重新判定。
4. 正常流在发出终帧前可能已经完成结算。若发送失败，保留已提交的结果和响应发送失败两个事实。未结算的流仍走 [`SyncStreamResponse.__call__`](../../maas_platform/chat_stream.py#L108) 原有的关闭和释放逻辑。日志不得再调用 `finish`、再释放执行名额或延长超时。
5. [`SyncIngress.finish`](../../maas_platform/sync_ingress.py#L212) 的返回值表示本次执行是否已被阻止。取 `UPDATE … RETURNING` 实际行的 `state/outcome` 和本次是否调用 `persist`，正常退出事务后才发 `commit=ack` 的 `sync_settled`。`COMPLETED` 可能对应 `REJECTED`，探针可能成功且无收据。无更新时不宣称新结算，保留[受保护的 UNKNOWN](../../maas_platform/migrations/024_record_only_unknown.sql)。

### 4.3 异步提交、重试和恢复

| 位置 | 记录规则 |
|---|---|
| [`submit_task`](../../maas_platform/api.py#L209) | 两个入口共用。新建和幂等复用都记录映射。准备输入失败、同键异体冲突、提交确认丢失时不声称创建了新任务。提交已确认后即使组装响应失败，仍可查到任务号 |
| [`claim`](../../maas_platform/service.py#L350) 和 [`begin_backend`](../../maas_platform/service.py#L413) | 每次领取产生新尝试号。领取时的额度决策与发送前的二次检查分开。派发意图写入未确认时保留原禁止发送行为。事务内出现 `authorized` 仍不能证明已发送 |
| [`_defer`](../../maas_platform/service.py#L501) 和 [`cancel`](../../maas_platform/service.py#L313) | 发送前归还记 `attempt_state=DEFERRED`，任务可能是 `QUEUED/CANCELLED/FAILED`。运行中取消只记录实际返回的 `CANCEL_REQUESTED`。取消和归还分别取各自事务提交后的状态 |
| [OCR 传输](../../maas_platform/ocr_connector.py#L150) | 复用一次传输的原判断。后端活动 `COMPLETED` 仍可能是上游拒绝，或随后解析、结果写入失败。文档和 Ovis 的[恢复探针](../../maas_platform/recovery.py#L16)复用适配器时按 `probe=true` 和同步尝试处理 |
| [`TaskService.finish`](../../maas_platform/service.py#L608) | 返回真只表示已提交状态变更，也可能是 `RETRY_WAIT/FAILED/CANCELLED`。用事务内已算出的实际状态、错误码和收据写入事实替代执行器的固定 `outcome=success`。失去任务所有权返回假，记 `no_change`，不覆盖新尝试 |
| [`recover`](../../maas_platform/service.py#L689) | 领取任务的临时执行权到期后，旧尝试可能为 `LEASE_EXPIRED`，任务另进 `RETRY_WAIT`。保留各自状态。原生路由的旧活动可一直 `UNKNOWN`，后续新尝试成功不能改判旧活动 |

**事务与日志分离。** [数据库上下文](../../maas_platform/db.py#L21)退出时才确认提交。事务内只保存有界的待发字段，退出后投递。嵌套调用由最外层事务拥有者发一次结果。原有事务内的准入观测保持原时间点，禁止等待磁盘。`created=false` 的提交按 `commit=no_change` 标记。明确回滚且本次未写入时用 `no_change` 和错误码区分正常复用。若提交结果不明，记录 `commit=unconfirmed, receipt=unknown`，原异常照常传播。即使提交成功，进程也可能在写日志前退出。排障时以业务库和收据为准，禁止依日志补账、重试、释放配额或隔离 GPU。

批量恢复只暂存前 100 条变更摘要，超出时记省略数量。[批量过期](../../maas_platform/service.py)这类当前只返回影响行数的操作只记数量，禁止为追求覆盖率新增逐行查询。缺少单笔结算时查询工具必须提示核对任务或活动记录。

### 4.4 耗时口径

| 字段 | 起止点 |
|---|---|
| `request_ms` | API 收到请求至本次请求处理退出，含应用内等待与发送 |
| `admission_ms` | 同步进入 `_admit` 至允许或拒绝，含等待额度 |
| `task_age_ms` | 异步从任务创建到本次领取的近似时长。取领取操作已返回的 `updated_at − created_at`，两者是 PostgreSQL 事务时间，负值省略。重试时包含之前的执行，不能叫纯排队耗时 |
| `upstream_ms` | 本次开始调用 GPUStack 至读到终态、失败或中止，包含传输和上游排队，流式还可能受下游读取速度影响 |
| `first_output_ms / max_idle_ms` | 同一起点至首段有效正文、相邻有效正文的最大间隔。沿用 [`StreamDeadline`](../../maas_platform/chat_stream.py#L48) 的正文判据，心跳和空片段不算。缺两段正文不填间隔 |
| `persist_ms` | 本次进入结果保存逻辑至事务提交返回或报错，包括写文件、等待锁与提交时间 |

`request_ended` 汇总 `request_ms/admission_ms`，`task_claimed` 记录 `task_age_ms`，`upstream_ended` 汇总上游与正文时间，结算事件记录 `persist_ms`。计时对象在开流时交给流响应使用，原请求函数返回时不提前结算。

这些时段会重叠，不相加计算总耗时。内存中累计时间点，事件产生时取值。无法取得起止点时留空。视频生成耗时只认进入推理引擎至生成完毕，MaaS 侧时长不能替代，缺引擎证据时为未知。

## 5. 输出、脱敏与资源限制

### 只允许经过校验的字段

- 事件按固定字段构造，枚举核对取值，ID 核对来源、格式和长度，模型及容量池只取注册配置。时间和数量必须为有限非负数。嵌套对象仅允许容量事件已登记的键。未知可选字段丢弃，必填字段不合法则丢弃该事件并计数。禁止把任意字典、字符串、异常或原始日志消息直接放入 JSON。
- 不记录凭据、项目和用户身份、幂等键、原始执行令牌、客户自填 ID、地址、URL、查询参数、任意路径、请求与响应内容、图片、提示词、模型输出、连接串、异常堆栈。特别是[同步收据 ID](../../maas_platform/metering.py#L118)包含执行令牌，`X-Usage-ID`、`usage_id`、`source_id`、完整收据和用量详情路径也禁止输出。
- 按[锁定依赖](../../requirements-maas-tested-lock.txt)测试真实进程。API 启动时关闭 Uvicorn 默认访问日志，用经过脱敏的请求摘要替代。给 `uvicorn.error` 单独配置安全输出，保留已登记的启动、停止与故障类别，禁止输出异常文本和参数。执行器与观察器不再依赖根日志器放行全部 INFO。对 `httpx/httpcore`、数据库驱动及异步事件循环的错误也只放行固定类别，捕获进程和线程未处理异常时保留原退出行为。
- 显式接管旧 `uvicorn.error.capacity_admission` 和 `maas.* / maas_platform.*` 的部署输出，避免父子日志器重复打印。对未迁移的调用点建立固定事件映射，将 `sync_timeout` 的请求号和超时阶段并入现有请求或上游事件，将 `attempt_failed` 的任务号和固定异常类别映射至 `operation_failed`，用 `model_context_omitted` 和固定 `reason` 保留模型详情告警。禁止记录器自身出错时由默认 `handleError` 把原消息、参数或堆栈写回标准错误。防护范围为接入的 MaaS 应用进程，不能据此保证 Nginx、Docker、GPUStack 或下游日志已脱敏。

### 慢输出与丢失

**推理路径不等待写盘。** 生产者只校验允许的原始类型，复制有界字段、赋时间和序号，非阻塞投递给进程内一个后台写线程。写线程负责 JSON 编码和标准错误输出。禁止在持有业务锁时等待线程、队列空间或外部服务，不使用远程日志客户端。

| 项目 | 首轮试验值与行为 |
|---|---|
| 每进程队列 | 1,024 条，最后 128 个位置留给异常、结算和请求结束。按计数限制普通事件入队，不等待空位。完全满时连重要事件也可丢弃，不能阻塞请求 |
| 单条上限 | 一般事件 4 KiB，容量发布最多 32 KiB。投递前限制字符串长度、键数及池数，队列中字段预估总量上限 4 MiB，另测 Python 对象开销。超出时整条丢弃，禁止把截断内容当作完整预算。发布预检须验证现有全量池清单可输出 |
| 故障 | 按 `invalid/oversize/queue_full/write_failed` 计数。写失败做有界退避，不重放原事件。输出恢复时写 `log_dropped`，持续异常时至多每 60 秒汇总一次，失败继续累计，不递归写日志 |
| 启停 | 写线程为后台线程。初始化失败时禁用该输出并尝试一次固定告警，不让诊断故障改变业务结果。退出最多等待 1 秒，不延长业务排空时限。强杀和持续堵塞可能丢失队尾及丢失摘要 |

轮转指日志达到大小上限后换新文件并淘汰最旧文件。[现有 Compose](../../deploy/maas/control-plane/stacks/maas-core/compose.yaml#L166)只给运维代理显式配置轮转，核心三角色的有效设置须先核对部署现场。建议仅对这三个服务试用 `json-file`，每容器 `max-size=20m`、`max-file=3`。一套各一个容器的名义文件预算约 180 MiB。按实际实例数、轮转开销和保留的旧容器另计，不改 Docker 全局默认。若已有更严格的空间限制，保留并复测。

每角色实测每分钟日志增长量，用可用日志字节数除以峰值每分钟增长量估算可检索分钟数，再用实际轮转核对。容器删除后不能承诺历史仍可查。故障窗口如需保留，只归档脱敏后的必要证据。尚未确定保留天数，不承诺固定期限。

## 6. 只读排障工具

以下为拟议用法。运维先按 [maas-core 运行手册](../../deploy/maas/control-plane/stacks/maas-core/README.md#运行与依赖)加载原有的两个有序环境文件，使用手册定义的 `core` 函数。`REPO` 指向含工具的受控代码目录，`START/END` 为带时区的起止时间。工具只读标准输入，参数 `--request-id`、`--task-id`、`--attempt-ref` 三选一。仅允许规范的服务端 ID，禁止传原始执行令牌和收据 ID。

```bash
( set -o pipefail
  core logs --no-color --no-log-prefix --since "$START" --until "$END" api executor capacity-observer 2>&1 |
    python3 "$REPO/scripts/maas/log_trace.py" --request-id "$REQUEST_ID"
)
```

采集前确认目标角色和副本数。将两路输出送入同一解析器，禁止原样回显 Compose 的错误。仅当采集和解析均正常退出时采信结果。管道失败、缺少预期容器或窗口不完整，均需标为采集不全，不能解释为查无记录。

1. 对输入先限长再解析，默认最多读取 64 MiB、保留 50,000 条脱敏事件。兼容 v1 JSON 和已知旧格式的 `capacity_published`、`capacity_admission`、`capacity_transport`、`sync_timeout`、任务领取与释放行。旧格式只提取已校验字段，忽略原文。遇到超限、未知版本、坏行或丢失摘要，显式标明窗口证据可能不全。工具不落临时文件。
2. 在内存里先建立请求、任务、尝试的确定映射，再回查所有关联事件，允许日志乱序。请求查到复用任务时展示原任务的尝试，标明共享来源。仅把同代次同池的发布作为背景，禁止通过共享预算把其他请求并进来。查询任务详情和取消操作与提交分列。
3. 按 `run + seq` 去除 v1 同一事件的重复输入。旧格式缺少序号，保留原行次序，不按时间去重。v1 同键异内容提示冲突。进程内按序号排序，跨进程以关联关系分组、时间辅助排序。输出列出已确认步骤、时长、失败位置、提交证据和缺口，默认不回显原始行。查无结果应报告“该窗口未找到证据”，禁止推断没有执行。

### 示例

以下为虚构的 v1 事件节选。第一条是提交请求，后两条来自执行器。它们通过 `task_id` 相连，不需要把 HTTP 请求上下文传给执行器。

```jsonl
{"v":1,"ts":"2026-12-22T01:02:03.010Z","level":"INFO","role":"api","event":"task_submitted","run":"aaaaaaaaaaaaaaaa","seq":11,"request_id":"req_11111111111111111111111111111111","task_id":"task_22222222222222222222222222222222","created":true,"task_state":"QUEUED","commit":"ack"}
{"v":1,"ts":"2026-12-22T01:02:03.120Z","level":"INFO","role":"executor","event":"task_claimed","run":"bbbbbbbbbbbbbbbb","seq":23,"task_id":"task_22222222222222222222222222222222","attempt":1,"attempt_ref":"3333333333333333333333333333333333333333333333333333333333333333","task_state":"RUNNING","commit":"ack"}
{"v":1,"ts":"2026-12-22T01:02:05.670Z","level":"INFO","role":"executor","event":"task_settled","run":"bbbbbbbbbbbbbbbb","seq":27,"task_id":"task_22222222222222222222222222222222","attempt":1,"attempt_ref":"3333333333333333333333333333333333333333333333333333333333333333","task_state":"SUCCEEDED","attempt_state":"SUCCEEDED","commit":"ack","receipt":"written","persist_ms":12}
```

仅输入上述三行时，可确认新建、领取和成功提交。有收据写入确认。缺少响应发送和上游传输行，不能还原客户接收情况或上游耗时。同步流式故障的预期查询摘要如下。

```text
请求       Chat 流式，应用已发送响应头 200
上游       读到正文，等待下一段超时，未确认终态
结算       sync_state=UNKNOWN  outcome=UNKNOWN  commit=ack  receipt=not_written
响应       未观察到最后一段发送返回，客户接收情况未知
下一步     按原业务记录核对，不能据日志自动重发
```

## 7. 实施计划

以下是后续开发顺序，本轮只提交设计文档。每一阶段独立审查、测试和提交，先让读取工具兼容，再切换写入。第 5 阶段通过前不改变现役日志格式。

| 阶段 | 改动与产物 | 通过条件 | 人日粗估 |
|---|---|---|---:|
| 1. 固定基线 | 盘点三个进程的实际启动命令、日志驱动、轮转设置、验收脚本和外部运维解析方式。用合成数据固定旧格式与 v1 字段样例、脱敏规则和性能基线 | 确认每个旧字段的去向，尤其是 OCR 客户号查法、各池额度和时间戳。未知消费者列出负责人和迁移方式 | 0.5 |
| 2. 公共模块与读取工具 | 新建 `diagnostics.py` 和 `log_trace.py`。实现白名单、进程隔离、有界输出、旧日志读取和新旧混查 | 未改线上写入。并发、写入堵塞、异常输入、敏感字段、乱序与丢失用例通过 | 1–1.5 |
| 3. API 和同步推理 | 引入 `http_diagnostics.py`，接入 [API](../../maas_platform/api.py)、[限制器](../../maas_platform/limits.py)、同步入口和两种流解析器。复用准入及发送事件 | 终态与响应发送可分开查询，异常和断连不多结算、不漏释放。对照原有 API 响应和超时行为 | 1–2 |
| 4. 异步与观察器 | 在 [任务服务](../../maas_platform/service.py)、执行器、OCR 适配器、[准入](../../maas_platform/capacity_admission.py)、[发送](../../maas_platform/capacity_trace.py)和观察器接入。迁移消费日志的测试和运维说明 | 从重复提交查到同一任务和各次尝试，丢失提交确认不误报，原额度判断、收据和文件内容不变 | 1–2 |
| 5. 隔离验证与发布准备 | 核对[业务镜像构建](../../deploy/maas/control-plane/config/maas-core/Dockerfile)包含所有新增文件，更新候选启动配置、轮转、运维查询与回退手册 | 本地和隔离验收分别留证，混合版本可查，完成一次回退演练后再决定发布 | 1.5–2 |

按一名熟悉代码的工程师估算，**完整交付约 5–8 人日**，不含排期、现役变更窗口和跨团队迁移。初评的 2–4 人日只覆盖基本日志统一和主要调用点。细查后增加了真实进程脱敏、混合格式读取、事务异常与慢输出验证。没有历史数据库迁移、日志回填或新服务运维成本。

### 兼容性策略

- [现有容量测试](../../tests/maas/test_automatic_capacity_integration.py#L192)会按旧日志器名称和字符串前缀解析 JSON。[超时](../../tests/maas/test_sync_timeouts.py#L82)、[执行器排空](../../tests/maas/test_executor_drain.py#L86)和[模型详情](../../tests/maas/test_model_detail_protocols.py#L67)测试也有文本断言。先增加同一组事实的新旧格式对照，再迁移为断言事件字段。保留授权次数、预算代次、占用与上限、尝试对应、时序、异常脱敏等原断言。
- 每个进程一次只写一种格式。工具先支持旧格式，隔离通过后逐个角色切换为 v1。旧格式没有的事实保持未知。运行时不复制两份事件、不从任意旧字符串自动生成新事件。不能同步升级的消费者先保留其原角色版本。
- 同步更新 [OCR 接入说明](../api/CONSUMER-OCR.md)、[容量取证](DYNAMIC-CONCURRENCY-IMPLEMENTATION.md#降额验收的逐笔取证2026-12-01)和[运维手册](../handbooks/OPERATIONS.md)。不改变 OpenAPI、HTTP 错误和重试规则，不依赖[尚未上线的调用号方案](USAGE-METERING.md)。

## 8. 验收与回退

### 本地回归

| 场景 | 必须能证实的结果 |
|---|---|
| 多请求并发、跨线程、多个执行器与进程重启 | 记录无串号，单个事件只输出一次。按请求号、任务号和尝试号查询得到一致的关联关系。相同时间、模型、用量的请求不靠顺序配对 |
| 401、413、422、429、503 | 应用内拒绝可定位到失败阶段，派发前拒绝无虚构上游事件。分别模拟推理前异常和成功后保存失败，保留原 `retryable` 语义。扩展 [API 例子测试](../../tests/maas/test_openapi_examples.py) |
| [Chat](../../tests/maas/test_chat_stream_integration.py)、[Responses](../../tests/maas/test_responses_integration.py)、[超时](../../tests/maas/test_sync_timeouts.py) | 正常、截断、上游拒绝、错误终帧、缺终帧、首段/停顿/总超时、结算前后断连。HTTP 200 可与未知结果并存。断连不重复提交，执行名额释放一次 |
| [幂等复用](../../tests/maas/test_inline_tasks_integration.py#L98)、[快捷 OCR](../../tests/maas/test_consumer_ocr_integration.py)、[文档任务](../../tests/maas/test_document_tasks_integration.py) | 新建和复用分开，提交确认丢失、失去执行权、取消、归还、重试、恢复、迟到响应均与原库一致。旧尝试未知、新尝试成功时只出现一次真实成功计量 |
| [容量发布](../../tests/maas/test_capacity.py)、[单槽优先级](../../tests/maas/test_single_slot_sync_priority_integration.py)、[计量集成](../../tests/maas/test_metering_integration.py) | 三类容量事件字段和时序一致。按 [#128](https://github.com/WTaoGitHub/cybercafe-maas/issues/128) 的顺序在同一测试进程先跑计量再跑优先级，并单独跑一次，结果一致 |
| 真实 API、执行器、观察器和[原脱敏用例](../../tests/maas/test_integration.py#L859) | 在请求头、客户 ID、URL、路径、收据、换行、SQL 异常和线程异常放不同的合成标记，检查 stdout、stderr、容器日志及查询输出。原值、原始令牌、堆栈出现次数为零，健康与 CLI 输出不变 |
| 故障注入 | 卡住写线程、队列满、编码异常、标准错误关闭、进程中止和轮转。比较开启前后的任务、计量、重试和释放行为。输出恢复后能看到丢失摘要，工具能识别损坏、冲突与不完整窗口 |

### 隔离环境和发布

1. **性能对照。** 同一机器、同一业务版本和额度，使用受控上游固定响应，先预热。同步非流式、流式、异步各跑原版和候选版，交替至少三轮，每轮每类至少 1,000 笔。记录吞吐、应用请求耗时、首段时间、异步提交与结算时间的 P95（95% 的样本不超过该值）、CPU、进程内存、日志字节数和丢失量。对照各轮中位数。建议正常负载下吞吐下降不超过 5%，P95 增量不超过原值 5% 与 2 毫秒中的较大值，丢失数为零。若基线本身波动超过阈值，扩大样本再判断。堵塞试验单列，允许丢日志，业务不得因等待日志停顿。
2. **真实链路。** 在隔离环境通过 GPUStack 逻辑入口验证流式与非流式各一次成功和拒绝、异步新建与复用、恢复探针。逐笔核对客户端、诊断输出、原任务或同步活动、收据和监控。断流与提交异常在受控环境制造，不能给下游注入故障。未取得真实上游证据的部分明确标为未验收。
3. **发布。** 保存原镜像摘要、启动参数、轮转配置和回退材料。按[现有维护流程](../../deploy/maas/control-plane/stacks/maas-core/README.md#原机回退)暂停派发、核对在途任务，先观察器，再执行器，最后 API。同一镜像的角色需分别核对实际切换范围。确认额度刷新、健康检查与维护所有权，按现有流程运行恢复探针并核对未计量。仅恢复本次维护持有的暂停，接单后再用受控身份验证新任务和查询。禁止因缺日志重复提交客户请求。
4. **回退。** 出现敏感信息、错误关联、业务结果变化、正常负载丢失或性能超限即停止扩大范围。按原流程排空候选进程，恢复上一版镜像、启动命令与轮转配置，保留业务库、结果卷和调节器写前日志。若发现泄露，停止有问题的输出并按受控流程处置已有日志，不能只回退镜像。复核计量、在途、未知记录、额度和旧日志读取，再恢复服务。

只有现有进程的日志已能表达必要事实，且多机检索、轮转丢失或保留期限仍持续阻碍排障时，才重新评估集中式服务。届时需带上实际日增量、目标时间窗、丢失案例和检索工时。
