# 同步推理超时设计与模型配置

2026-12-22 · [决议 #154](https://github.com/WTaoGitHub/cybercafe-maas/issues/154) · [实现 adbd9692](https://github.com/WTaoGitHub/cybercafe-maas/commit/adbd9692e00dd339bc6e0c2c6eb8916d386ff7b5) · [隔离验收](../../results/sync-timeouts-20261222/REPORT.md) · [新 PC 现役验收](../../results/sync-timeouts-20261222/LIVE.md)

**按模型设置一次同步推理的总时限。流式请求再限制首次正文等待和两段正文之间的停顿。** 同一模型的 Chat Completions 与 Responses 共用这些配置。非流式请求可以用完整的执行预算等待最终响应。异步 OCR 继续分别管理单次执行和整项任务的期限。

本文区分三类数值。**仓库配置**是代码和清单的行为，**现场值**是指定时间的运行快照，**规划值**用于评估未来变更。2026-12-22 在新 PC 完成隔离验收后，已切换现役 MaaS 服务。Qwen4 总时限从 120 秒调整为 300 秒，两个生成入口的 Nginx 读取时限从 125 秒调整为 330 秒。调用方应查询目标环境的 [模型详情](MODEL-DETAIL.md) 确认实际版本。

- 需要接入模型时，直接看[配置示例](#configure)和[发布检查](#rollout)。
- 需要排查中断时，先看[请求经过的代理](#gateway)、[计时规则](#clocks)和[错误处理](#errors)。
- 需要调整数值时，先看[选值依据](#rationale)和[验收边界](#verification)。

## 1. 要解决的问题

[2026-10-20 的同步入口](https://github.com/WTaoGitHub/cybercafe-maas/blob/87b6e86b222bd729c0c2261935f434b37143f4cc/maas_platform/sync_ingress.py#L47) 已按 `min(max_runtime_s, 120)` 限制单次执行。[2026-12-15 接入 Qwen4](https://github.com/WTaoGitHub/cybercafe-maas/blob/118b441c2dddb207037036636fb60a1ab31e2b1d/deploy/gpustack-models/models/qwen4-35b-a3b-ud-q4-k-xl.yaml#L57) 时，模型清单也填了 120 秒。两处都有限制，单改清单不会生效。历史记录未给出以 Qwen4 长输出实测推导 120 秒的依据。

token 是模型计量输入和生成长度的单位。Qwen4 的上下文窗口是单次请求可容纳的输入与输出总量。按[多模态接口约定](../api/MULTIMODAL.md#单次请求的输出预算)，申请 8,192 个输出 token 时，图片、输入文字和消息模板合计最多占 33,792 − 8（引擎预留）− 8,192 = 25,592 个 token。这个计算只说明长度能否放下。输入处理和逐步生成都需要时间，模型也可能自然结束。提高执行时限不会提高输出上限。

旧规则下，即使模型一直生成正常文本，第 120 秒仍会中断。只放宽总时限又会让已停止生成的请求长时间占用并发名额。两类故障需要不同的判断依据。

| 方案 | 决策与依据 |
|---|---|
| 复用模型目录和流式事件解析 | 采用。两种协议都已解析增量和终态，可以识别真实进展。保留统一的有界总时限，限制缓慢或重复生成占用名额的时间 |
| 所有模型统一放宽到 300 或 600 秒 | 放弃。短文本和单图识别的故障发现会变慢，旧目录中为异步任务设置的长预算也可能意外放宽同步入口 |
| 由 GPUStack 或 Nginx 统一判断停顿 | 放弃。传输层看得到字节活动，无法区分正文、心跳和元数据。新 PC 的网关已经能容纳本次调整 |
| 非流式在内部转流式 | 暂缓。需要重新组装正文、结构化结果、终态与用量，并保持两种协议的错误语义一致 |
| 根据 GPU 实时负载、输入或申请长度动态算时限 | 暂缓。申请长度只是上限，现有样本不足以稳定预测不同硬件和并发下的耗时。首版按模型校准，客户不能在同步请求里覆盖时限 |

<a id="gateway"></a>
## 2. GPUStack 2.2.3 调研与新 PC 实际路径

### 同一个 1,800 秒在两条路径上含义不同

Higress 是 GPUStack 使用的网关，负责鉴权和路由。Envoy 是实际转发请求、执行超时策略的代理。worker 是运行推理实例的节点。`embedded` 描述网关如何部署，`direct` 描述网关把请求转发到哪里，两项可以同时成立。

```text
客户端 → MaaS 入口 Nginx → MaaS API → GPUStack 逻辑模型入口 → Higress / Envoy
                                                          ├─ Direct → 推理实例
                                                          └─ Worker → worker Python 代理 → 推理实例
```

Direct 模式由 GPUStack 网关选择实例。MaaS 始终访问 GPUStack 的逻辑模型入口，不能自行连接 worker 或推理引擎。GPUStack 还提供 Tunnel 分支，切换链路时需另外核查。参见 [E8 交互边界](ENHANCEMENTS.md#e8-231-interaction-boundary)。

| 位置 | v2.2.3 源码结论 | 对流式与非流式的影响 |
|---|---|---|
| Python OpenAI 兼容代理 | [非流式](https://github.com/gpustack/gpustack/blob/v2.2.3/gpustack/routes/openai.py#L280-L303)和[流式](https://github.com/gpustack/gpustack/blob/v2.2.3/gpustack/routes/openai.py#L413-L438)均以 `aiohttp.ClientTimeout(total=envs.PROXY_TIMEOUT)` 发出请求 | 经过这段代码时，默认单次出站请求总时限 1,800 秒。持续收到分片也不会重置 |
| worker Python 代理 | [转发代码](https://github.com/gpustack/gpustack/blob/v2.2.3/gpustack/routes/worker/proxy.py#L93-L126)同样设置 `total`。[默认模式](https://github.com/gpustack/gpustack/blob/v2.2.3/gpustack/config/config.py#L355-L357)及[目标选择](https://github.com/gpustack/gpustack/blob/v2.2.3/gpustack/gateway/utils.py#L252-L281)决定请求是否经过它 | Worker 模式多一层总时限，Direct 跳过此层 |
| 内嵌 Higress | [打包版本 2.1.9](https://github.com/gpustack/gpustack/blob/v2.2.3/pack/Dockerfile#L28) 的[配置转换](https://github.com/higress-group/higress/blob/v2.1.9/pkg/ingress/kube/configmap/global.go#L487-L531)将下游空闲时间写入 `streamIdleTimeout`。[路由模板](https://github.com/gpustack/gpustack/blob/v2.2.3/pack/rootfs/etc/gpustack/data/defaultConfig/configmaps/higress-config.yaml#L20-L31)的 `routeTimeout` 为 0 | 请求流持续有数据活动时，空闲计时被刷新。非流式长时间没有数据，也可能触发同一空闲限制 |

[环境变量定义](https://github.com/gpustack/gpustack/blob/v2.2.3/gpustack/envs/__init__.py#L25-L39)和[网关初始化](https://github.com/gpustack/gpustack/blob/v2.2.3/gpustack/gateway/__init__.py#L720-L761)给出了可配置的范围。

- `GPUSTACK_PROXY_TIMEOUT_SECONDS` 默认 1,800 秒。在上述 Python 代理中控制总时限，在内嵌网关中设置 `downstream.idleTimeout`。分别检查 Server 和实际经过的 worker 进程，修改某一进程的环境变量不会自动修改另一进程。
- `GPUSTACK_PROXY_UPSTREAM_IDLE_TIMEOUT_SECONDS` 默认 3 秒。打包模板中的上游空闲值为 10 秒，初始化逻辑会按环境值更新。它回收没有活动请求的上游连接，正在生成的请求停顿 3 秒不会因此被取消。
- `GPUSTACK_HIGRESS_EXT_AUTH_TIMEOUT_MS` 默认 30,000 毫秒，约束[网关外部鉴权](https://github.com/gpustack/gpustack/blob/v2.2.3/gpustack/gateway/__init__.py#L334)。这些是进程或网关级设置，上述路径没有按模型配置首段与正文停顿的开关。其他部署方式需重新核对实际加载的配置。

### 2026-12-22 11:24 北京时间的现场快照

新 PC 使用 GPUStack 2.2.3，Server 启动参数为 `--gateway-mode embedded`。集群 2 默认 `worker_config.proxy_mode=direct`，当时 5 个已注册 worker 均上报 `DIRECT`。再比对 Qwen4 实例所在节点、实例监听端口与 Envoy 实际选择的健康后端，目标与实例端口一致，区别于 worker 代理端口。由此确认这条请求路径没有经过 worker Python 代理。仅查看集群默认值不足以证明已有 worker 和实际路由已经切换。

两条 GPUStack 路由 `/v1/chat/completions` 与 `/v1/responses` 的运行值一致。

| 运行配置 | 现场值 | 具体作用 |
|---|---:|---|
| `route.timeout` | 0 秒 | 此路由未设置整体请求时限 |
| `retry_policy.per_try_timeout` | 0 秒 | 未设置每次尝试的独立时限。该字段不能用来判断是否启用了重试 |
| `stream_idle_timeout` | 1,800 秒 | 单个请求流长时间无活动时断开 |
| `downstream.idleTimeout` | 1,800 秒 | 回收空闲下游连接，与单个请求流的计时对象不同 |
| `upstream.idleTimeout` | 3 秒 | 回收空闲上游连接 |
| `connect_timeout` | 10 秒 | Envoy 建立到上游后端的连接 |
| 外部鉴权时限 | 30 秒 | 网关等待鉴权结果 |

按 [Envoy 超时语义](https://www.envoyproxy.io/docs/envoy/latest/faq/configuration/timeouts)，只考虑上述网关配置，连续有活动的流达到 30 分钟不会单凭该时长触发空闲超时，连续 31 分钟无活动则可能断开。此判断来自配置核查，未实跑 30 分钟的单次推理。300 秒同步预算在该路径上有足够余量，本次没有修改 GPUStack 或引擎。

<a id="clocks"></a>
## 3. 一次请求如何计时

| 限制 | 开始与结束 | 配置与默认值 |
|---|---|---|
| 等待并发名额 | 从同步准入开始，拿到名额即结束。仅允许等待的容量池会排队，其他请求可能直接返回 429 | `MAAS_SYNC_SLOT_WAIT_SECONDS`，默认 3 秒，范围 0–120 秒，0 表示不等 |
| 连接 GPUStack | MaaS 建立到 GPUStack 的连接。受剩余执行时间和适用的首段截止时间约束 | `MAAS_SYNC_CONNECT_TIMEOUT_SECONDS`，默认 5 秒，正整数 |
| 首次正文 | 从开始调用 GPUStack 到首段非空正文。包括连接、发出输入、GPUStack 内部等待、处理输入和等待响应头 | `streaming.first_output_timeout_s`，仅流式 |
| 输出停顿 | 从最近一次非空正文到下一段或合法终态。每段新正文重新计时 | `streaming.idle_timeout_s`，仅流式 |
| 总执行 | 从开始调用 GPUStack 到读到有效结果或终态。期间持续收到分片也不延长 | `max_runtime_s`，按模型和[目录兼容规则](#configure)计算 |
| 异步任务总期限 | 从任务受理起覆盖排队、执行、重试及结果保存。重试沿用原截止时间 | 标准任务 `timeout_seconds` 为 1–3,600 整数秒，默认值随驱动变化。快捷入口另有固定值 |

上传、MaaS 自身的鉴权和等待名额发生在同步推理计时之前。客户仍会感受到这些延迟。[入口 Nginx](../../deploy/maas/edge.nginx.conf) 的请求体相邻读取间隔为 15 秒，连接 MaaS 为 3 秒。[MaaS 鉴权客户端](../../maas_platform/auth.py#L20) 的 HTTPX 超时配置为 10 秒。它们与表中的 3 秒准入、5 秒连接，以及 Envoy 的 10 秒上游连接分别作用于不同步骤。向 GPUStack 发起推理后发生的网关鉴权和上游建连都消耗同步执行预算。

### 流式请求

SSE 是在一条 HTTP 连接内逐条发送事件的协议。响应头表示可以开始读事件，心跳表示连接仍有活动。MaaS 用**非空正文**判断模型生成进度。常说的 TTFT（Time to First Token）衡量首个输出到达前的等待，这里的观测点是 MaaS 收到首段非空文本，可能包含多个 token。

| 上游事件 | 如何处理 |
|---|---|
| Chat 的 `choices[0].delta.content` 为非空字符串 | 首次出现时转入停顿计时，后续每次出现重新计时 |
| Responses 的 `response.output_text.delta` 事件携带非空字符串 `delta` | 与 Chat 相同 |
| SSE 注释心跳、空文本、仅含角色的分片、`response.created`、单独的用量块 | 均不重置。当前解析器也未将单独的推理过程或工具事件计为正文 |
| 合法终态 | 立即按协议结算。没有正文也可先收到终态，例如明确的失败 |

[StreamDeadline](../../maas_platform/chat_stream.py#L48) 使用单调时钟。它按经过的时间计时，系统时间校准不会改变已经设定的截止点。设 `t0` 为调用起点，`T` 为总时限，`F` 为首次正文时限，`I` 为允许的停顿时间，`last` 为最后一次收到有效正文的时刻。

```text
总截止时间       = t0 + T
首次正文前的截止 = min(t0 + T, t0 + F)
首次正文后的截止 = min(t0 + T, last + I)
每次最多再等     = max(0, 当前截止时间 − 当前时刻)
```

[开流](../../maas_platform/sync_ingress.py#L339)和后续读取共用同一计时对象，防止等待响应头后再获得一份首段预算。即使事件已在缓冲区，读取后也检查截止时间。[Chat](../../maas_platform/chat_stream.py) 和 [Responses](../../maas_platform/responses_stream.py) 分别识别正文和终态。阶段截止与总截止重合时，错误阶段记为 `total`。

以 Qwen4 的 `T=300、F=120、I=120` 为例，三个数不能相加。

| 相对起点 | 收到的内容 | 下一次截止 | 原因 |
|---:|---|---:|---|
| 0 秒 | 发起推理 | 120 秒 | 等待首段 |
| 10 秒 | 响应头和角色信息 | 120 秒 | 尚无正文 |
| 15 秒 | 首段正文 | 135 秒 | 15 + 120 |
| 100 秒 | 新正文 | 220 秒 | 100 + 120 |
| 180 秒 | 新正文 | 300 秒 | 阶段截止与总截止相同 |
| 260 秒 | 新正文 | 300 秒 | 停顿计时允许到 380 秒，总时限只剩 40 秒 |

如果最后一段停在第 100 秒，之后只有心跳，第 220 秒触发 `idle`。如果从头到尾只有心跳，第 120 秒触发 `first_output`。若一直有正文却没有终态，第 300 秒触发 `total`。

### 非流式与异步请求

非流式调用通常只能在末尾拿到完整正文。即使连接仍有字节到达，MaaS 也无法据此判断生成进度。[非流式入口](../../maas_platform/sync_ingress.py#L268) 在连接和读完整个响应体外层设置总时限。Qwen4 可以等待 300 秒，首次正文和停顿的 120 秒均不适用。

异步任务由[任务服务](../../maas_platform/service.py)、[执行器](../../maas_platform/worker.py#L72)和 [OCR 连接器](../../maas_platform/ocr_connector.py#L102)共同约束。发起上游请求时，取单次执行剩余时间和整项任务剩余时间中的较小值。举例说，文档任务默认 900 秒，排队和前置处理用了 400 秒，即使单次执行上限为 600 秒，后续最多剩 500 秒，还要留出保存结果的时间。异步 OCR 连接器单独使用至多 5 秒的建连预算，调整同步环境变量不会改动它。

<a id="rationale"></a>
## 4. 参数如何选定

### Qwen4 为什么从 120 秒调整为 300 秒

[RTX 4080 SUPER 双路测试](../../results/qwen4-video-20261214/DUAL-150.md) 在一张卡上同时处理至多两个请求。GPU 时间由请求共享，全卡每秒输出总数不能用作一笔请求的生成速度。按 [150 窗原始 CSV](../../results/qwen4-video-20261214/dual-150.csv) 逐行计算，首段后平均输出速度近似为 `(output_tokens − 1) / (client_s − first_s)`。分子扣除已收到的首个 token，分母排除首次等待。首段可能有多个 token，因此这是客户端近似值。

| 观测量 | 结果 | 解释 |
|---|---:|---|
| 首段等待 P95 / 最大值 | 10.58 / 11.81 秒 | P95 取升序第 143 笔，约 95% 的样本不超过该值 |
| 单请求输出速度 P50 / P5 | 116.36 / 73.66 token/秒 | 按升序第 `ceil(p × 150)` 笔取值，分别为第 75、8 笔。P5 代表这批请求中较慢的一端 |
| 最长实际输出 | 2,583 token | 该批没有直接测到 8,192 token，以下为外推 |

首轮估算可用 `首次等待 + 目标输出 token 数 / 较慢单请求速度`。以 8,192 个 token 计算，按 P50 速度仅生成约 70.4 秒，按 P5 速度约 111.2 秒。后者再加 10.58 秒首段等待就约 121.8 秒，已经越过 120 秒。把两个不同指标的分位数相加只用于检查余量，不能当作整笔请求的 P95，也无法从这批数据推出超时发生率。

| 参数 | 采用值 | 取舍 |
|---|---:|---|
| 首次正文 | 120 秒 | 多图请求生成前要先处理图片和提示词。[早期并发对照](../../results/qwen4-video-20261214/CONCURRENCY.md)中，新实例双路 5 窗的最长首次等待为 108.73 秒。保留原 120 秒等待空间，避免将预热后 150 窗的较低耗时直接当成冷启动边界 |
| 正文停顿 | 120 秒 | 早期一笔请求在约第 518 个输出 token 处停顿，同时另一笔处理 22,472 个输入 token 用了 103.3 秒。两者时间重叠，103.3 秒是另一笔的输入处理耗时，不能据此断定停顿精确时长或原因。首版保留宽松值，后续单独测最大正文间隔 |
| 总执行 | 300 秒 | 在约 122 秒的估算之外，为更长输入、并发竞争、速度波动和传输留出余量。可作一次保守检查，若首段接近 120 秒，按 73.66 token/秒生成 8,192 个 token 约需再等 111 秒，合计约 231 秒。300 秒仍有约 69 秒余量。停顿和生成变慢可能消耗这部分时间 |
| Nginx 读取 | 330 秒 | 非流式可能直到执行结束才返回数据。入口须能等过 300 秒，另留 30 秒用于鉴权、准入、处理和返回。该余量需要在实际链路复核 |

讨论初期曾考虑让 Qwen4 等待 600 秒。当时的输出上限为 8,192，测试和外推支持先用更短的 300 秒验证。尤其非流式没有停顿检测，直接设 600 秒会让无响应请求额外占用名额最多 300 秒。**300、120、120 是首版工程取值，未承诺一定能输出满 8,192 个 token。**

讨论过的 16,384 / 420 秒、32,768 / 600 秒仅为规划示例。按 [#151](https://github.com/WTaoGitHub/cybercafe-maas/issues/151) 放开 Q4_K_XL 的申请值后，仍沿用 300 秒总时限。申请 32,768 个输出 token 时，扣除引擎预留的 8 个位置，输入最多可占 1,016 个 token。通过长度校验也可能超时。

### 其他模型和公共设置

- **Qwen3.5-9B** 主要用于短文本，[上下文共 2,048 个 token](../../results/qwen35-context-20261216/README.md)。[历史工单测试](../../results/qwen35-min-tokens-300s/README.md)中，14–16 路并发的首段 P95 为 1.461–2.812 秒，整笔 P95 为 8.047–9.395 秒。沿用 60 秒总时限，先取 30 秒首段和 30 秒停顿，能在总时限前发现无进展。工单样本没有覆盖全部满窗口请求，也未测出 30 秒的停顿分位数。
- **OCR** 已有明确的识别、提取和文档任务期限，缺少可连续观察的生成正文。保留原预算，避免延长所有识别请求的故障等待。文档模型的 600 秒是异步单次执行预算，与 Qwen4 早期候选值相互独立。
- **准入 3 秒、连接 5 秒** 沿用原默认。短等待可吸收名额刚好释放的情况，持续满载时尽早让客户退避。GPUStack 无法建连时单独尽快失败，无需占用完整生成时间。这两项按平台配置，不随模型输出长度成比例放大。

<a id="configure"></a>
## 5. 不同模型如何配置

### 当前清单

表中单位均为秒。`—` 表示该模式不适用。两个生成模型都支持 Chat 和 Responses。流式和非流式使用同一个总时限。

| 模型与清单 | 调用场景 | 总执行或单次执行 | 流式首次正文 | 流式停顿 | 异步任务期限 |
|---|---|---:|---:|---:|---|
| [Qwen4-35B-A3B-Lite-EDL](../../deploy/gpustack-models/models/qwen4-35b-a3b-ud-q4-k-xl.yaml) | 同步多图、长文本 | 300 | 120 | 120 | — |
| [Qwen3.5-9B-FP8-POA](../../deploy/gpustack-models/models/qwen3.5-9b-fp8.yaml) | 同步短文本 | 60 | 30 | 30 | — |
| [PP-OCRv4](../../deploy/gpustack-models/models/maas-ocr.yaml) | 非流式 Chat、异步单图识别 | 25 | — | — | `/ocr` 固定 120，`/tasks` 默认 120 |
| [OvisOCR3](../../deploy/gpustack-models/models/ovisocr3.yaml) | 异步信息提取 | 60 | — | — | `/tasks` 默认 120 |
| [Unlimited-OCR-2](../../deploy/gpustack-models/models/unlimited-ocr-2-nfs.yaml) | 异步多页文档解析 | 600 | — | — | `/tasks` 默认 900 |

### 模型目录与公共配置

下例从各自清单的 `maas.catalog` 摘出时间字段，合并展示便于比较。修改对应的**内部逻辑键**，保留原目录的 `driver`、`revision`、`upstream_model` 和其他必填字段。不要将这个节选直接覆盖整个目录，也不要写入 GPUStack 的 `model.backend_parameters`。

```yaml
maas:
  catalog:
    qwen4-35b-a3b-ud-q4-k-xl:
      max_runtime_s: 300
      streaming:
        first_output_timeout_s: 120
        idle_timeout_s: 120
    qwen3.5-9b-fp8:
      max_runtime_s: 60
      streaming:
        first_output_timeout_s: 30
        idle_timeout_s: 30
    ocr.default:
      max_runtime_s: 25
    ocr.ovisocr3:
      max_runtime_s: 60
    document.unlimited-ocr-2:
      max_runtime_s: 600
```

1. [目录校验](../../maas_platform/config.py#L145)要求 `0 < max_runtime_s ≤ 3600` 且数值有限。建议配置整数秒，以便模型详情完整公开。
2. [协议校验](../../maas_platform/model_detail.py#L89)只允许支持流式 Chat 或 Responses 的模型配置 `streaming`。对象中必须恰好包含以上两个字段，值均为正整数秒，各自不得超过 `max_runtime_s`。两者不要求相同。填空对象、只填一项、填 0 或为 OCR 添加该对象均会被拒绝。
3. [同步预算计算](../../maas_platform/adapters.py#L139)以是否存在合法的 `streaming` 配置区分迁移状态。配置后，流式和非流式均取 `max_runtime_s`。省略时，旧目录保留 `min(max_runtime_s, 120)` 且不启用分段计时。**仅把旧清单的 `max_runtime_s` 改为 300 仍只会得到 120 秒。** 当前仅支持非流式的模型若需突破这一上限，必须先扩展协议与迁移规则，不能伪造流式能力。
4. 公共准入和连接参数属于 [MaaS 进程环境](../../maas_platform/config.py#L91)。部署时检查变量是否传入 API 容器。[核心栈](../../deploy/maas/control-plane/stacks/maas-core/compose.yaml)已传入连接变量。若要覆盖准入默认值，需核对部署模板是否也传入 `MAAS_SYNC_SLOT_WAIT_SECONDS`。异步总期限由[任务协议](../../maas_platform/schemas.py#L10)管理，不写入 `streaming`。

对于新增的生成模型，先核对 [sync_protocol](../../maas_platform/adapters.py#L126) 对逻辑键和驱动的判断。只给某一路由设置 `streaming` 无法让它取得 Chat 或 Responses 能力。本文表中的 Qwen4 专指 Q4_K_XL 对应的 Lite-EDL，其他量化版本使用独立的目录键，不继承这组新时限。

### 给新模型定初值

1. **先选调用方式。** 需要持续展示正文时测流式，需一次性读取结构化结果时也测非流式。若业务本身允许提交后排队和取回结果，按已有异步协议评估。仅增加时限不会给模型新增调用方式。
2. **按真实负载分组。** 记录模型版本、硬件、每副本并发、输入长度与图片数量、申请及实际输出量。分别测冷启动后的首笔、预热后单路、目标并发和长短请求混跑。全卡吞吐不能替代单请求速度。
3. **分别取值。** 同时记录到首段正文的时间、两段正文及末段至终态之间的最大间隔、请求总耗时。首段慢先看输入处理和排队，生成中停顿先看同卡并发与长输入竞争。为两个阶段分别选择可接受的尾部等待和余量。无正文终态、自然结束和超时样本单独统计。
4. **检查能否完成目标输出。** 用第 4 节的公式外推，再用实际长输出验证。总时限要容纳合理的慢请求，也要符合名额占用和失败发现要求。若只出现首段超时，单独提高总时限不会解决问题。若一直有正文却触及总时限，单独提高停顿上限也无效。
5. **检查整条链路。** 先确认最长非流式等待和流式最大静默时间能被每一层代理及客户端容纳，再发布。模型版本、GPU 类型、并发数、上下文或输出上限改变后重新测量。

<a id="errors"></a>
## 6. 超时后如何处理请求和用量

**MaaS 停止等待只能证明本次调用结束，无法单独证明引擎已经停止执行。** 同步请求没有幂等去重。如果请求已经送达，再发一次可能重复推理和计量。

| 发生阶段 | 客户端可见结果 | MaaS 处理 |
|---|---|---|
| 准入名额不足或等待到期 | 429 `SYNC_CAPACITY` 或 `SYNC_CONTROLLER_CAPACITY` | 未向推理后端发出请求。按[重试规则](../api/README.md#同步推理的-429-和-503)检查 `retryable` 后退避 |
| 建连或取得连接失败，确认未发出推理请求 | 503 `UPSTREAM_CONNECT_FAILED`，`retryable=true`。超时才带 `timeout_phase=connect` | 已登记的同步活动按确认未执行结束，不写成功收据 |
| 结果不明，非流式或尚未向客户开流 | 503 `UNKNOWN_BACKEND_ACTIVITY`，`retryable=false` | 记录 `UNKNOWN`，不自动重发 |
| 已开流，超时且终态不明 | HTTP 状态仍为 200。连接可写时 Chat 在 `error` 对象中报告错误，Responses 发送 `type=error` 事件 | 不伪造结束标记，不凭部分正文生成成功收据 |
| 客户端断开或缺少合法终态 | 可能只看到断流，无法再发送错误 | 未确认完成时按结果不明处理。已提交的终态与收据仍然有效 |
| 达到 token 上限且收到合法终态 | Chat 为 `length`，Responses 为 `incomplete` 且原因为 `max_output_tokens` | 按实际用量结算一次。正文可能被截断，不能据此假设 JSON 完整 |

[HTTP 错误](../../maas_platform/api.py#L113)和流内错误在可判定超时时提供 `timeout_phase`，值为 `connect`、`first_output`、`idle`、`total`。Chat 和普通 HTTP 错误从 `error.timeout_phase` 读取，Responses 流内错误从事件顶层读取。超时日志用 `sync_timeout`、请求 ID 和 `phase` 关联。无终态的普通断流可能没有阶段字段。

[同步入口](../../maas_platform/sync_ingress.py#L132) 在准入成功时写入 `sync_activity.deadline`，数据库据此处理未正常结束的活动。生成请求使用与 HTTP 执行相同的秒数预算。数据库在登记时起算，进程在调用上游前启动单调时钟，两者起点可能相差少量调度时间。流式分片不会顺延数据库期限。[过期检查](../../maas_platform/service.py#L727)处理仍为 `DISPATCHING` 的记录，缺少后端完成证据时转为 `UNKNOWN`。

排查时保留请求 ID、模型、协议、时间和最后收到的事件类型，先[对账](../api/README.md#用量列表分页与对账)。未查到收据也不能证明请求没有执行。MaaS 不据此隔离整张 GPU 或改写网关。可用性和副本恢复仍由 GPUStack 管理。

<a id="rollout"></a>
## 7. 发布前后如何检查

### 代理与客户端

[入口配置](../../deploy/maas/edge.nginx.conf#L82) 只把 `/maas/v1/chat/completions` 和 `/maas/v1/responses` 两个路径的 `proxy_read_timeout` 调整到 330 秒，并关闭 Nginx 自动切换上游。该规则按路径生效，因此同一路径上的同步 OCR 也经过这个代理设置，应用仍执行 25 秒预算。其他路径保留原有设置。

[Nginx 的读取超时](https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_read_timeout)限制相邻两次读取之间的等待。非流式若一直没有响应数据，入口必须能等过最长的准入、处理、执行和返回时间。流式收到心跳可以让传输层继续等待，MaaS 的正文时钟仍可能到期。客户端要分别核对整个请求的总期限和等待下一块数据的读取期限。客户总期限还要给上传、鉴权、准入和网络传输留出时间。

330 秒仅覆盖本版最长 300 秒同步执行加预留时间。后续若上调执行预算，必须重新核对 Nginx、GPUStack 实际路由、客户端和外部网关。若经 KC 或 KeyCompute，交由相应维护方核对下游时限。本次没有验证或变更下游系统。

### 目录、能力快照和回退

1. 按[发布流程](../../deploy/maas/MODEL-ONBOARDING.md#设置同步生成时限)从目标环境的完整目录生成候选。仅改 MaaS 时限且部署不变时，保留既有模型 ID、路由和版本，可复用[部署验收记录](../../scripts/maas/accept_model.py#L19)。不要同时替换引擎参数或用另一环境的清单覆盖现役部署。
2. 用同版代码执行 `preflight`，核对变更清单、基线和候选摘要。若只有这两个模型发生升级，发布时指定 `--upgrade qwen4-35b-a3b-ud-q4-k-xl --upgrade qwen3.5-9b-fp8`。若改变了未完成任务依赖的目录定义，先按发布规则排空相关任务。
3. [能力快照](../../maas_platform/model_snapshot.py)在发布时生成并绑定目录及平台代码。先校验代理配置，再协调切换服务、目录、名称记录与快照。单独改 YAML 不会改变运行中服务的详情。回退时恢复匹配版本的服务、发布目录与入口，禁止手工拼接新旧快照。
4. 经目标入口查询 `GET /maas/v1/models/{model_id}`。按[模型详情生成逻辑](../../maas_platform/model_detail.py#L248)，各入口时限相同时读 `limits.execution_timeout_seconds`，不同时分别读 `endpoints[路径].execution_timeout_seconds`。公开值只含整数秒，省略不代表无限制。对两个生成入口分别检查 `streaming_timeouts.first_output_seconds` 和 `streaming_timeouts.idle_seconds`。异步入口查看 `fixed_task_timeout_seconds` 或 `default_task_timeout_seconds`。
5. 分别执行两种协议的流式与非流式请求，对照详情、代理、活动到期时间、终态和用量。详情 200 只能证明能查询模型，不能替代真实推理。Qwen4 的[完整响应示例](examples/model-detail/qwen4.json)和[客户计时规则](../api/README.md#生成模型同步超时)可供核对。

例如，设置好测试环境的 `MAAS_BASE_URL` 和 `MAAS_API_KEY` 后，可用以下只读命令提取 Qwen4 的时限。`jq` 按完整入口路径保留分段配置，便于同时检查两个协议。

```sh
curl --fail --silent --show-error \
  -H "Authorization: Bearer ${MAAS_API_KEY}" \
  "${MAAS_BASE_URL}/maas/v1/models/Qwen4-35B-A3B-Lite-EDL" |
  jq '{total: .limits.execution_timeout_seconds,
       stages: (.endpoints | map_values(.streaming_timeouts))}'
```

这版配置的 `total` 应为 300，两个入口的 `first_output_seconds` 和 `idle_seconds` 均应为 120。若仍看到总时限 120 且分段配置为空，先比对目标环境、已发布目录和服务实际加载的快照。

<a id="verification"></a>
## 8. 已验证的结论与复测范围

**现役验收。** 通过新 PC 客户入口验证了 Qwen4 的 Chat 和 Responses 流式、非流式长输出。四种组合均有达到 8,192 个输出 token 的样本。实测均在 120 秒内结束，超过旧时限的验证来自下方隔离实验。详见[现役发布和逐笔结果](../../results/sync-timeouts-20261222/LIVE.md)。

**隔离验收。** 2026-12-22 在新 PC 上使用回环地址的候选 Nginx、独立 MaaS API、独立数据库和两个静态并发名额，通过现役 GPUStack 路由调用真实 Qwen4。每笔申请 8,192 个输出 token。以下摘录自[十笔验收明细](../../results/sync-timeouts-20261222/REPORT.md)。

| 条件 | 流式结果 | 非流式结果 |
|---|---|---|
| 短输入，无附加延迟 | Chat 66.167 秒、Responses 63.565 秒，均达到上限 | Responses 65.369 秒达到上限，Chat 54.650 秒自然结束，输出 6,578 |
| 长输入，均为 23,117 个输入 token | Responses 72.240 秒达到上限，首段 6.375 秒 | Chat 70.536 秒达到上限 |
| 测试程序暂停读取 80 秒 | Chat 130.216 秒达到上限，最大正文间隔 80.014 秒 | Responses 104.267 秒自然结束，输出 2,204，未覆盖旧边界 |
| 非流式暂停读取 130 秒 | 未执行 | Responses 198.082 秒、Chat 198.816 秒，均达到上限 |

十笔均为 HTTP 200，每笔恰好一条用量事件和一份收据，未出现 `UNKNOWN`。未加延迟的六笔均在 120 秒内结束。暂停由隔离 API 在读取真实上游响应时注入，引擎在此期间可能继续生成。这组测试证明候选入口和 MaaS 能等待超过旧边界，不能用含暂停的总时长反推生成速度，也不能推断 GPUStack 经历了同等时长的无数据等待。

| 验收项目 | 证据或剩余范围 |
|---|---|
| 首次响应头等待、只有心跳或空事件、正文后停顿、持续输出到总时限、非流式响应体缓慢返回、连接失败的重试边界 | [本地短时限测试](../../tests/maas/test_sync_timeouts.py)覆盖。未在实机故意消耗完整 300 秒触发失败 |
| 目录升级、旧目录兼容、模型详情、入口配置、断流和计量 | [发布测试](../../tests/maas/test_model_publication.py)、[模型详情测试](../../tests/maas/test_model_detail_protocols.py)、[入口测试](../../tests/maas/test_container_ingress.py)、[Chat 流式测试](../../tests/maas/test_chat_stream_integration.py)和 [Responses 测试](../../tests/maas/test_responses_integration.py)。当次合计 1,658 项通过，19 项因可选依赖或专用运行环境缺失跳过 |
| 现场复测 | 使用[长输出复测工具](../../tests/maas/fixtures/README.md#qwen4-同步长输出)，独立记录自然耗时和人为暂停。新 PC 当次也查询了 9B 详情，未对 9B 重做长输出或停顿校准 |
| 后续校准 | 在目标并发和动态准入下混跑长短请求，比较短请求延迟、名额占用、最大正文间隔和 `UNKNOWN` 数量。跨外部客户网关时单独验收整条链路。更换 GPUStack 版本或代理模式后重新核查有效路径 |
