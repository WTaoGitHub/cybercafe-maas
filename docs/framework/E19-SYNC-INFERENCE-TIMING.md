# E19 · 同步推理结算日志的三个耗时字段

2026-12-24 · [Issue #161](https://github.com/WTaoGitHub/cybercafe-maas/issues/161) · **已按评审意见修订，待确认，未实现、未部署。** 独立于已完成的 [E18](MAAS-LOGGING.md)，沿用现有日志级别、脱敏、投递和回退规则。下文均为拟议行为。

## 1. 用请求号判断慢在哪一步

[准生产长输出验收](../../results/sync-timeouts-20261222/LIVE.md#L21)有两笔成功的 Chat 流式请求。一笔总共 7.604 秒，客户等了 6.408 秒才看到正文。另一笔总共 52.486 秒，首段只等了 0.281 秒，随后输出了 8,192 个 token。两笔都正常计量。这里的时间来自验收客户端，无法从既有结算日志倒推出相同数据。

运维拿到服务端 `X-Request-ID` 后，沿用[按请求号查询](MAAS-LOGGING.md#6-按标识分步排障)，在原有 `sync_settled` 行内查看三个可选值。以下为同一条日志的字段摘录示例，单位均为毫秒。

```json
{"event":"sync_settled","stream":true,"admission_ms":18,"first_output_ms":6408,"upstream_ms":7500,"commit":"ack","receipt":"written"}
```

1. 准入用时 18 ms。若这里耗时长，按同一请求号核对 `capacity_admission` 的额度和占用，同时检查准入事务及线程调度。
2. 发起上游请求后 6,408 ms 才读到首段正文。可再查输入长度、GPUStack 排队与模型处理输入的情况。仅凭此数无法区分其中各项。
3. 从首段到协议终态约 1,092 ms（7,500 − 6,408）。若这段偏长，结合输出长度和客户端慢读情况排查。首段耗时已包含在上游耗时中。三个字段不能相加得到客户总等待时间。

## 2. 记录范围和计时边界

只扩展已有诊断对象的[同步入口](../../maas_platform/api.py#L205)，覆盖 `/maas/v1/chat/completions`、兼容入口 `/gpustack/v1/chat/completions` 和 `/maas/v1/responses` 原本可进入结算的请求。非流式最多两个字段，流式最多三个。未启用诊断、未传入 `SyncTrace` 或原本没有 `sync_settled` 的调用不补发日志。异步 OCR 仍按新建、领取、发送、结算的已有时间戳排查。异步任务、快捷入口、探针均不为采集新增调用路径。

| 字段 | 起点 | 终点 | 如何解释 |
|---|---|---|---|
| `admission_ms` | 在调用 `_admit` 前 | 该调用成功返回令牌和路由后 | 包括线程池调度、准入事务、额度等待及重试。排除鉴权、输入准备和其后的上游调用 |
| `first_output_ms` | 与 `upstream_ms` 共用起点 | MaaS 首次识别非空正文增量 | 仅流式。含连接、请求发送、网关等待和正文到达前的处理。响应头、心跳、角色、空字符串、用量都不算正文 |
| `upstream_ms` | 客户端已创建，原有发送记录点之后，进入 `client.stream` 调用之前 | 非流式完整读完响应体，或流式识别有效协议终态 | 包含期间发生的网络、调度和转发等待，可能受下游慢读影响。截止于计量和数据库结算之前 |

以上是 MaaS 观测值。首段可能包含多个 token，上游调用时长不能用于计算引擎实际生成时长、计费或判定 GPU 是否空闲。两个计时区间之间的准备工作、结算、客户收取终帧的时间不在表内。客户仍感觉慢时，需核对入口和调用方证据。

### 采集位置

- **共同路径。** 在 [`_infer` 的两个准入分支](../../maas_platform/sync_ingress.py#L318)各自包住一次 `await self._admit(...)`。不移动图片准备、输入名额释放或[等待循环](../../maas_platform/sync_ingress.py#L181)，不在循环或事务内计时。`_admit` 返回后、进入 `try ... finally` 清理保护（[非流式](../../maas_platform/sync_ingress.py#L337) / [流式](../../maas_platform/sync_ingress.py#L427)）之前，数据库已写入 `DISPATCHING` 记录并占用并发槽位；因此记录准入结束时刻必须合并进自带异常隔离的 [`trace.admitted`](../../maas_platform/inference_trace.py#L43) 或经 [`diagnostics.isolate`](../../maas_platform/diagnostics.py#L334) 包裹，禁止在此空窗内裸执行取时或诊断语句。上游计时起点在[非流式](../../maas_platform/sync_ingress.py#L345)和[流式](../../maas_platform/sync_ingress.py#L435)均于 `record_transport` 之后、进入 `client.stream` 之前单独取时，禁止复用 [`StreamDeadline`](../../maas_platform/sync_ingress.py#L422) 的起始时刻（其早于客户端创建和 `record_transport`）。现有 `capacity_transport.start_at` 使用日历时间，只用于关联。
- **非流式。** 在 `aiter_bytes()` 正常读完后取一次结束时间，在读完后的终态检查、解析和组装返回值之前。仅在现有路径已确认响应终态时采用这个读完时间。HTTP 200 在两协议下统一须通过 JSON 解析及对应输出校验（Chat 生成路径走 [`chat_output`](../../maas_platform/sync_ingress.py#L383)，Responses 走 [`response_output`](../../maas_platform/responses_connector.py#L239)，非生成类 Chat 亦须通过 JSON 解析）才采用该读完时间；HTTP 200 但因非法 JSON 或缺字段抛出 `OUTPUT_INVALID` 时省略 `upstream_ms`，不提前依赖 [L368](../../maas_platform/sync_ingress.py#L368) 的 `terminal` 标记。完整且已确认的非 200 终态拒绝响应仍可采用该读完时间，结合状态码、错误码判断。提前断流、超限或终态未确认时省略。
- **流式首段。** 保持 [`StreamDeadline`](../../maas_platform/chat_stream.py#L54) 零改动，不向超时状态机添加诊断字段。[Chat](../../maas_platform/chat_stream.py#L208)（`delta.content`）和 [Responses](../../maas_platform/responses_stream.py#L54)（`response.output_text.delta`）调用 `deadline.progress` 时已在循环内读取 `now = asyncio.get_running_loop().time()`；复用这个 `now`，由 `SyncTrace` 直接记录首次遇到的非空正文增量时刻，首段记录后直接短路跳过，后续增量不覆盖。不加逐片读钟、回调、解析、编码或投递，也不改变未配置分段超时模型的原逻辑。断连、超时或取消时 `SyncTrace` 已直接持有已观测到的首段时刻，无需在 [`SyncStreamResponse.__call__`](../../maas_platform/chat_stream.py#L125) 清理后再从 `StreamDeadline` 搬运。
- **流式终点。** [Chat](../../maas_platform/chat_stream.py#L173) 已有合法结束原因且收到 `[DONE]` 时取值。[Responses](../../maas_platform/responses_stream.py#L41) 在 `response_output` 验证 `response.completed`、`response.incomplete` 或 `response.failed` 通过后取值。两处均早于计量准备和 `settle`。不把单独的 `[DONE]`、流关闭或清理完成当成终态。开流阶段收到非 200 状态码（[sync_ingress.py#L441](../../maas_platform/sync_ingress.py#L441)）不写入上游结束时刻，与下表“开流被拒仅记 `admission_ms`”保持一致。有效失败终态也能测时，成功与否沿用原业务判断。

### 缺失与异常

| 场景 | 原有结算日志可带的字段 |
|---|---|
| 准入拒绝、鉴权失败，未进入结算 | 无。保留原有决定或失败事件，不给 `operation_failed` 增加字段 |
| 已准入，建连失败、首段前超时或开流被拒 | 仅 `admission_ms`，保留已有 `timeout_phase` 或错误码 |
| 首段后超时、断连或缺少合法终态 | `admission_ms`、`first_output_ms`，不以超时时限代替上游时长 |
| 完整非流式响应且确认终态，或流式合法终态但无正文增量 | `admission_ms`、`upstream_ms` |
| 有正文且终态有效，之后结算失败或客户断开 | 三项均可保留。提交、收据和客户是否收到终帧分别判断 |

每项还须有有效的起止点。按一次 `attempt_ref` 解释一组耗时。若提交确认丢失后又清理，同一尝试原有的多条结算事实全部保留，耗时只附在 [`SyncTrace.publish`](../../maas_platform/inference_trace.py#L68) 遍历的首条结果，后续清理行不重复、不补算。首条丢失时按证据不全处理。

## 3. 性能和故障隔离

### 请求路径

1. 只在已有诊断对象时采集。端点统一取当前事件循环的 `loop.time()`，即不受系统时间校准影响的单调时钟。每笔最多增加四次取时，分别为准入前后、调用前、完整响应或终态。首段复用已有时刻。禁用采集时不增加读钟。无论输入大小、轮询次数和输出片段数如何，都不增加日志调用或队列项。
2. 每次调用只保存固定数量的数值，归当前请求所有。准入与调用计时留在事件循环线程。结算线程仍只提供结算事实。严禁捕获请求体、响应对象、异常原文或实时数据库行。无新任务、线程、锁、等待、数据库或网络操作。
3. 记录时刻的辅助操作单独隔离异常，不包裹业务调用，不拦截取消。尤其在准入成功（`_admit` 返回）到 `try ... finally` 清理保护生效之间，取时与写入必须放在 `trace.admitted` 内部或经 [`diagnostics.isolate`](../../maas_platform/diagnostics.py#L334) 隔离，防止诊断异常导致跳过 `finish` 而泄漏并发槽位。沿用 [E18 清理与结算顺序](MAAS-LOGGING.md#4-推理与结算保护)，保持 `StreamDeadline` 零改动，不移动截止时间、不重置预算、不在事务中投递。`finish` 返回至设置 `settled` 和发送终帧之间不插入采集、计算或日志调用。
4. 在原有 `publish` 生成首条摘要时才转换毫秒，按 `int((end - start) * 1000)` 向下取整。实测不足 1 ms 可为 0，缺失不能填 0。对端点缺失、非有限值、逆序、越界或转换异常，舍弃受影响的字段。若首段晚于有效终点，舍弃首段。原结算信息始终独立构造，不能让可选字段损坏整行。

### 日志格式和查询兼容

- 沿用 `v=1`、事件、级别和标识。只扩展 [`sync_settled` 独立白名单](../../maas_platform/diagnostics.py#L38)，不改共享 `_RESULT`。复用 [`_uint`](../../maas_platform/diagnostics.py#L136) 的非负整数范围，拒绝布尔、字符串和浮点输入。在线端只合并已验证的数字，不让坏值到达会拒绝整条事件的 [`snapshot`](../../maas_platform/diagnostics.py#L206)。离线读取仍严格拒绝非法行并提示证据不全。
- 保留 32 个字段、普通事件 4 KiB 上限和原队列容量。实现期用合法最大长度样本验证上限，无须提前编码整行。若超限，先收窄可选数据，禁止靠提高上限或丢弃原摘要通过验收。
- [查询工具](../../scripts/maas/log_trace.py#L87)使用同仓库的严格白名单校验。新工具要能按 `request_id` 或 `attempt_ref` 查询旧行、新行及两者混合的窗口，缺字段就省略。旧工具遇到新字段会抛出校验错误并**整行丢弃**新版 `sync_settled`、提示证据不全；发布前须清点并同步更新**全部**受控查询目录中的脚本和配套 `maas_platform`，验证可读取旧日志后再切换日志写入端。不能只复制脚本、漏更任一查询目录或放行任意字段。

## 4. 实施计划

以下是后续工作，预计 **1–1.5 人日**，假定可复用现有测试夹具和 Linux 隔离环境，不含部署窗口。每阶段通过后再进入下一阶段。若基线、模拟上游或隔离环境不能复用，先说明缺口并重估。

| 阶段 | 预计人日 | 工作与完成条件 |
|---|---:|---|
| 1. 字段规则与查询兼容 | 0.25 | 锁定实施前已启用 E18 的对照版本和短流/非流式验证入口。扩展 `sync_settled` 白名单与非负整数校验，补齐旧行、新行、混合查询及非法值测试，先让查询端兼容 |
| 2. 准入与非流式 | 0.25–0.5 | 在 `SyncTrace` 和 `sync_ingress` 接入固定边界，落实准入返回后的异常隔离和两协议统一的 HTTP 200 输出校验口径。用可控时刻验证等待、响应体读取、终态确认与结算延迟；注入准入空窗和转换故障后，原响应、收据、槽位释放与日志仍完整 |
| 3. 流式 | 0.25–0.5 | 保持 `StreamDeadline` 零改动，Chat 和 Responses 复用已读取的 `now` 直接写入 `SyncTrace`。核实上游起点独立于 `StreamDeadline`、开流拒绝不记上游耗时、逐片新增读钟与投递次数均为 0，通过首段、无正文、慢读、断连、多次结算和并发隔离检查 |
| 4. 轻量隔离验证与交接 | 0.25 | 固定候选镜像，在目标 Linux 隔离环境完成短流专项对照、非流式抽检和日志字节增量核对。清点全部受控查询目录清单、保存脱敏结果及回退步骤，补查询手册并单独给出发布判断。此阶段不直接切换准生产 |

## 5. 验收和回退

### 行为回归

在 MyMacbook 复用 [同步日志](../../tests/maas/test_diagnostics_sync.py)、[流式](../../tests/maas/test_chat_stream_integration.py)、[超时](../../tests/maas/test_sync_timeouts.py)和[查询](../../tests/maas/test_log_trace.py)用例。用测试侧固定时刻验证数值，真实调度只核对先后关系。不得通过替换整个事件循环的时钟让超时测试失真。

| 场景 | 必须看到的结果 |
|---|---|
| 可控分段延迟 | 准入等待只增加 `admission_ms`。首段前延迟同时增加两个上游字段。首段后延迟只增加 `upstream_ms`。推迟结算不改变三项。非流式没有首段字段 |
| 正文和终态 | 空增量、心跳和用量不触发首段。首段只取一次。覆盖两协议正常、截断、无正文、非法终态及响应拒绝。非流式 HTTP 200 但 JSON 非法或 `chat_output` / `response_output` 失败（`OUTPUT_INVALID`）时两协议统一省略 `upstream_ms`；流式开流被拒仅记 `admission_ms`。适用字段齐全，两项上游时间同时出现时满足 `first_output_ms ≤ upstream_ms` |
| 异常与清理 | 429、503、连接失败、首段和空闲超时、总超时、终态前后断连、取消、提交未确认再清理，逐项核对第 2 节。在 `_admit` 返回后立即注入诊断异常，仍能正常派发或在失败时执行 `finish` 释放槽位（无 `DISPATCHING` 泄漏）。`StreamDeadline` 原有超时语义不变。响应、超时阶段、原有事件数、写入次数、名额释放与 A 相同，不重复发送或计量 |
| 诊断与并发 | 两笔并发使用不同节奏，不串号。注入诊断读钟或转换失败，保留原结算行。关闭诊断时行为不变。对比单片和密集小片段的新增时钟调用（为 0）、投递次数及日志大小，核对无敏感内容 |
| 查询与交接 | 新旧混读、非法类型、未知字段、旧工具读新行（整行拒绝并提示证据不全）、缺行和截断均有预期结果。保留原有错误退出状态，不掩盖证据缺失 |

### 隔离对照

目标 Linux 隔离环境用实施前版本 A 与仅增加本项的候选版 B，同依赖、同名额、同输入、同模拟上游和日志输出条件，均开启 E18 并走 `create_deployed_app` 部署入口。MyMacbook 结果只用于开发回归。复用 [E18 隔离条件](../../results/e18-phase4/REPRODUCE.md#隔离条件)，不连接现役库或重放客户请求。

**不重复的重型验证及依据。** E19 不改动 [`diagnostics._Writer`](../../maas_platform/diagnostics.py#L247) 的队列、写线程、阻塞丢弃或退出路径，也不改动 `executor`、`observer` 进程和数据库锁内代码；且 [E18 混合压测脚本](../../tests/maas/benchmark_e18_baseline.py#L28)只测非流式和异步 OCR，不走流式路径，单笔微秒级时钟增量比环境毫秒级轮间波动低三个数量级。因此本次**不再重复 E18 的 6 轮万笔混合稳态+突发压测，也不再重复三进程 60 秒标准错误阻塞与退出试验**，沿用 [E18 收口证据](../../results/e18-phase4/CLOSEOUT.md)。

- **短流专项对照。** A、B 各三轮，分别在独立目录运行 [短流用例](../../tests/maas/e18_gate.py#L278)的 `candidate --samples 40` 模式（[e18_gate.py](../../tests/maas/e18_gate.py#L41) 的 `original/reference` 使用旧工厂，不能作为本项的 A）。Chat 和 Responses 各测单片、128 片慢读，每种每轮 40 笔。由[客户端](../../tests/maas/e18_isolated.py#L159)独立记录首段 P95、最大值、最长相邻正文间隔和读完整条流的时间。单片没有相邻间隔。核实两端均产出原日志、只有 B 携带三个新字段且数值合理、无 `log_dropped`、无新增超时或异常断流、成功数与收据逐笔一致。首段 P95 增量不超过 `max(A × 5%, 2 ms)`，尾部连续三轮超过 A 三轮最高值时定向复核；最长相邻正文间隔不得持续退化。确认新增读钟和日志投递次数不随片段数增长。
- **非流式与日志字节抽检。** 在同套隔离环境补充非流式成功、确认拒绝及非法 HTTP 200 样本，核对 `admission_ms`、`upstream_ms` 符合第 2 节边界且收据与成功数一致。保存并对比 A、B 的 API 日志字节数（不保存日志原文），确认单行远低于 4 KiB 上限且字节增幅符合 24 小时留存预算。重定向文件仅反映应用输出，实际含容器封装的增长在发布后单独核对。
- **复核终点。** 记录 A 的轮间波动、B 与 A 的差和日志字节增量。只做一次正式对照，同一候选和条件最多一次定向复核。先查基线波动，不用波动覆盖主门槛或正确性失败。复核后仍超线、证据不足、字段口径不符或原日志丢失则暂缓发布。

### 后续发布条件

待另行批准发布时，先清点并升级**全部**受控查询目录中的 `log_trace.py` 与配套 `maas_platform`（核实可正常读取现役旧日志），再核对现役镜像摘要与配置可回退、日志增长和磁盘预算符合[至少 24 小时回查要求](../handbooks/OPERATIONS.md#日志交接和满一天复查)。重建前归档并核对接缝。切换后按已授权的同步样本核对耗时、原计量及流式终帧，满一天核实真实留存。若影响推理、结算、超时或原日志完整性，停止扩大范围，按原排空流程保全候选日志，回退到本次切换前登记的真实镜像和配置，保留可读两个版本的新查询工具。无需数据库迁移或下游改动。
