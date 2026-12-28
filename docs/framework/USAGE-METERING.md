# 模型服务用量设计

2026-12-23 · [E16 / #140](https://github.com/WTaoGitHub/cybercafe-maas/issues/140) · **首版设计，按请求号查询尚未上线。** 已上线接口以[客户手册](../api/README.md#用量与收据)和 [OpenAPI](../api/openapi.yaml) 为准。

**首版优先保证同步计量准确，并只新增 `GET /maas/v1/usage-requests/{request_id}`。** 调用方可用发起同步推理时的 `X-Request-ID` 查询项目内匹配的每次执行、计量状态和完整收据。无号仍正常计量。所有既有客户端均可按原方式调用。

| 调用方遇到的情况 | 首版处理 |
|---|---|
| 同步响应丢失或流式输出中断 | 用发送前保存的请求号[查询计量状态](#5-按请求号查询)。查询不会发起推理 |
| 两次同步请求使用同一个号 | 独立受理。两次都成功且适用计量就有两张收据，按 `usage.id` 分别入账 |
| 入口未收到有效请求号 | 跳过关联，仍可[按收据 ID 或用量列表核查](#现有查询和对账) |
| 异步任务提交或复用 | 保留原有任务幂等、任务详情和按任务 ID 查用量的接口。首版不建立异步请求号关联 |

## 1. YAGNI 审查

**采纳同步可选关联，暂缓异步关联。** 先校验流式用量、成功提交条件和对账时间，再在 MaaS 服务入口验证同步查询。以当前对外 API 兼容性为实施和发布条件，无需等待特定下游改造、代理排期或公网路由开放。

| 依据 | 决策 |
|---|---|
| [接入约定](SERVICE-ACCESS-POLICY.md#项目和服务凭据)与[部署决策](../../deploy/maas/MODEL-ONBOARDING.md#长期架构决策)采用单业务项目、一个任务库和项目级凭据 | 沿用项目授权，凭据可轮换。调用方保管凭据及订单映射。MaaS 不增设用户、价格、扣费或退款功能 |
| [同步验收](../../results/qwen4-parameters-20261216/MAAS.md#对账与清理)中 44 次用量完全相同。响应丢失时，服务端返回的请求号和收据 ID 也可能丢失 | 模型、时间、数量不足以定位一次调用。允许调用方事先选号，同号返回全部匹配项。暂缓[同步幂等与结果重放](https://github.com/WTaoGitHub/cybercafe-maas/issues/5) |
| [现有任务幂等](../api/README.md#幂等规则)已支持相同键、相同请求复用任务，任务详情和按任务 ID 查询都能取回收据 | 保留这些路径。暂缓异步关联、同一任务多号查询和异步四态查询，避免在任务受理、URL 预检、复用和所有尝试上新增写入与查询逻辑 |
| [本次审查](https://github.com/WTaoGitHub/cybercafe-maas/issues/140#issuecomment-7982973993)复现了提前、重复、归属冲突的流式计数。2026-12-23 准生产快照中 75,753 张收据有 14 张生成时间和列表筛选时间处于不同分钟 | 优先校验计数，区分[三种时间](#对账时间和完整性)。样本包含测试流量，未发现北京时间跨日记录，不能据此保证跨日永远一致 |
| [网关实测](P0-GATEWAY.md)中一次 503 对应三次后端调用。[十页文档样本](../../results/unlimited-ocr-2/20261207-real-maas-document-token-receipt/measurement.json)普通输入为 12,198 个 token，文档去重后为 9,045 个 | GPUStack 统计用于运维。按业务结果和适配器校验生成 MaaS 收据，保留两张成功事件表，[精简方案](ENHANCEMENTS.md#e16-success-metering)独立评审 |

### 已上线 API 兼容边界

以下规则同时适用于启用前、启用后与回退。首版唯一新增的调用方式是[同步请求号查询](#5-按请求号查询)。模型、凭据、请求体、路由权限、错误格式和重试语义均沿用上线版本。

| 已有接口 | 必须保持的行为 |
|---|---|
| [Chat Completions 和 Responses](../../maas_platform/api.py#L190) | `X-Request-ID` 可不传，不强制 UUID。仍由服务端独立生成响应请求号。保持 HTTP 状态、响应体、流式事件、`include_usage`、`X-Usage-ID` 的既有返回条件和流式失败语义 |
| [标准任务与快捷 OCR](../../maas_platform/api.py#L245) | 保留幂等键选取、请求指纹、202 新建、200 复用和冲突处理。新查询不得影响任务提交、取消、重试、结果下载或异步计量 |
| [已有用量查询](#现有查询和对账) | `/usages` 的筛选项、排序和游标、按收据 ID 与按任务 ID 的读取、任务详情中的 `usage` 和 `usage_type` 均保留。收据继续使用 `sync` 和 `task`，不增加请求号、关联时间或入账序号 |
| 计量异常 | 不改写历史收据，不因计量校验改变推理正文。仅对新执行中不可信的计数使用现有 `unavailable` 语义。没有成功提交证据时走现有故障路径，禁止发布未落库的收据 ID |

### 成本和替代路径

按一名熟悉本项目的工程师粗估，含本地回归及隔离验收，不含生产切换。各行是替代方案，工时不叠加。

| 路径 | 估算与取舍 |
|---|---|
| 仅修正流式计数、成功提交检查和对账说明 | 约 1–2 人日。可单独交付，丢失同步响应后仍可能无法核对单笔执行 |
| 上述修正加同步关联、四态查询、入口与发布回归 | **首版采用。** 约 3–5 人日。复用[同步准入事务](../../maas_platform/sync_ingress.py#L163)和[收据表](../../maas_platform/migrations/006_ocr_usage_records.sql)，只为启用后的同步执行建立关联 |
| 同时支持同步与异步关联 | [前版设计](https://github.com/WTaoGitHub/cybercafe-maas/blob/14d6bace164dc628f6bd4da4745f6d4ecc825150/docs/framework/USAGE-METERING.md)原估 4–7 人日，另有此次发现的计量校验工作。会引入任务复用写入、历史尝试核查等成本，待有明确需求再评审 |

## 2. 谁提供哪种事实

| 来源 | 可信范围 | 消费者 |
|---|---|---|
| GPUStack 原生 Usage | 网关记录的请求和 token 消耗，按日期、模型路由及 API Key 观察趋势 | 运维核查流量、重试和异常 |
| MaaS 请求号关联（新增） | 同一项目、同一请求号对应的同步执行集合 | 按号定位来源，逐项查状态与收据 |
| MaaS 的 `ocr_usage_records` | 经模型校验且已提交的最终收据，覆盖生成模型和 OCR。沿用历史表名 | 下游按收据逐笔入账 |
| MaaS 的任务、同步活动和两张成功事件表 | 调用状态、探针、失败和运维成功数。合法免计量和部分历史成功可能没有收据 | 排障、监控和独立核验 |
| 下游的订单与计费记录 | 订单与执行的关联、计价单位、价格版本、扣费或挂起结果 | 下游业务 |

现役 GPUStack v2.2.3 可在 **Usage → Tokens** 查询，也可在管理侧调用 `GET /v2/usage/meta` 和 `POST /v2/usage/breakdown`。2026-12-18 只读核验中，12 月 16 日与 17 日按日相加共 2,383 次网关请求、36,911,206 个 token，与合查一致。按路由、密钥筛选和分页结果一致。这组汇总包含测试流量，不能据此推算客户账单。原生按配置时区和网关完成日汇总，起止日期均包含。上报不完整时[采集器可能补估 token](https://github.com/gpustack/gpustack/blob/v2.2.3/gpustack/server/metrics_collector.py#L170-L246)，[汇总接口](https://github.com/gpustack/gpustack/blob/v2.2.3/gpustack/routes/usage.py#L1026-L1090)无法逐条排除估算。v2.3.1 的[请求标识](https://github.com/gpustack/gpustack/blob/v2.3.1/gpustack/schemas/model_usage_details.py#L106-L124)也可能被回退请求共用。

因此推理仍只走 GPUStack 逻辑模型入口。MaaS 从该次推理响应读取真实用量，生成收据无需再查管理接口。下游只持有已登记的推理凭据。运维在异常时按同一时区、路由及相关新旧密钥核查差异，考虑探针、失败、原生直发和文档去重。差额不能补写个人用量，也不能触发自动扣费。

## 3. 一张收据说明什么

沿用[收据结构](../../maas_platform/metering.py)。`id` 是永久去重依据，`source_type + source_id` 标识唯一执行来源，库内的 `model + revision` 固定执行时的内部模型 ID 及版本。模型改名、下架和价格变动都不重写历史。结果文件过期不删除收据。

按 [#141](https://github.com/WTaoGitHub/cybercafe-maas/issues/141)，[两款 Qwen](../api/README.md#qwen-模型-id) 的用量筛选接受内部 ID 或当前对外 ID。这两款模型的收据（包括历史收据）统一用当前对外 ID 展示 `model`，`revision`、收据 ID 和用量不变。

**按请求号查询沿用现有收据的模型名。** [响应映射表](../../maas_platform/model_id_mappings.json)在现役目录中只改写上述两款 Qwen。[异步提交](../../maas_platform/api.py#L245)将 `PP-OCRv4` 归一为 `ocr.default`，[生成收据](../../maas_platform/worker.py#L157)时使用任务保存的模型名，[按收据 ID 查询](../../maas_platform/api.py#L337)时仍返回 `ocr.default`。`OvisOCR3` 和 `Unlimited-OCR-2` 同样沿用[客户手册中的兼容名称](../api/README.md#按调用方式查找)。

`source_type` 沿用现有的 `sync` 和 `task`。新查询只返回 `sync`，无需传入该字段。已有列表仍可返回两类收据。

| `source_type` | 调用方式 | `source_id` |
|---|---|---|
| `sync` | 同步调用，包括流式和非流式请求 | 同步执行 ID |
| `task` | 异步提交，受理后通过任务 ID 查询结果 | 任务的 `id`，可用于按任务 ID 查询用量 |

Token 是模型处理输入和生成输出时使用的计数单位。不同模型的计量依据如下。

| 调用 | 何时出一张收据 | 可用数量与限制 |
|---|---|---|
| 生成模型的 Chat Completions | 合法响应，结束原因为 `stop` 或 `length`。流式还要收到 `[DONE]` | 上游 `prompt_tokens`、`completion_tokens` 分别记为输入、输出 |
| Responses | `completed`，或[现有适用模型](../../maas_platform/responses_connector.py)明确因 `max_output_tokens` 而 `incomplete`。流式须收到匹配的终态事件 | 读取 `input_tokens`、`output_tokens`。保留客户端原始截断状态 |
| 单图 OCR | 已校验为单张图片，结果有效，包括有效空结果 | `successful_images=1`。有真实报告时可同时披露 token |
| 文档 OCR | 整份任务成功，页数通过校验 | `successful_pages` 记录逻辑页数。token 只认 `usage.document_tokens`，内部重叠窗口、渲染图和重试不累加 |
| 两个 Chat 路由中的合法 OCR 透传未通过单图计量校验 | 业务成功但不出收据，记录[同步免计量依据](#同步完成与免计量依据) | 保留原有成功事件，不能按事件数推算图片或 token 用量 |
| 既有异步本地适配器 `mock`、`local.sha256` | 继续沿用[原有完成逻辑](../../maas_platform/worker.py#L143)，成功也不出收据 | 不新增异步豁免字段 |
| 被拒绝、失败、取消、探针、执行情况未知 | 无成功收据。未确认执行结果记为 `UNKNOWN` | 已消耗算力也不推算客户用量。不得因缺收据盲目重发 |

计量按模型适配器选取一条规则。Chat 入口传入单图 OCR 时只适用 OCR 规则。两种生成协议都按[上游实际报告](../api/RESPONSES.md#用量截断与重试)取值，图片和缓存已包含在输入中，思考已包含在输出中。

`final` 表示 MaaS 已验证执行结果并提交收据，客户端可能丢失最后一包。下游如需按实际交付收费，应另核对自己的交付记录。HTTP 200、业务状态 `SUCCEEDED`、收到部分文本或单独看到 `usage` 均不足以证明收据已经提交。

**区分真实零值、不可用和未出收据。** 输入、输出必须成对为有效非负整数，校验标准用量时，若有总量则必须等于两者之和。文档计数独立校验，不与含重叠窗口的标准总量比较。真实上报的 0 有效。缺失或无效时保留成功收据并写 `tokens.status=unavailable`、原因及两个 `null`。若价目表要求 token，下游挂起核查。若按页收费且页数有效，可用页数。单价从下游价目表选取，同一张收据不能因同时披露页数和 token 就默认收两次。暂不支持缓存折扣、推理 token 分价等需要独立明细的价格规则。

### 流式 Chat 的用量校验

[当前实现](../../maas_platform/chat_stream.py#L147)会保留最后一个带 `usage` 且 `choices=[]` 的分片，可能误采信提前或重复报告的计数。首版在生成**新收据**时核对计数是否可信，保持[现行流式契约](../api/openapi.yaml#L7240)和[分片兼容性](../../tests/maas/test_openapi_examples.py#L1172)。

1. **先确认生成终态。** 仍须收到合法的 `stop` 或 `length` 和 `[DONE]`。缺少成功终态时沿用已有错误或未知处理。只有部分正文或用量数据不能生成成功收据。
2. **分开保存透传分片和收据校验状态。** 仅 `choices == []` 且含 `usage` 键的分片算独立用量分片，`usage: null` 也计一次。普通生成分片所带的 `usage` 和不含该键的空 `choices` 心跳都不计次，也不补齐最终计数。
   - **透传。** `usage_chunk` 仍保留最后一个独立用量分片，沿用模型名映射。成功提交后，若 `include_usage=true` 且有该分片，就在 `[DONE]` 前发送。收据校验失败不清空或改写它，不截断正文，不新增 HTTP 错误。
   - **收据。** [向上游请求用量](../../maas_platform/sync_ingress.py#L398)不受客户端 `include_usage` 控制。独立记录首个候选、报告次数、是否早到及响应 ID 是否冲突。仅采信全流唯一且位于 `finish_reason=stop` 或 `length` 之后、`[DONE]` 之前的独立报告，见[正常分片顺序](../../scripts/api/validate_openapi.py#L169)。后续合法分片不能消除已发现的异常。
3. **只在收据侧核对响应 ID。** 对同一流各分片的 `id` 只比较非空字符串。缺失、`null`、空串和非字符串均忽略，不做类型转换，不与请求头或服务端请求号比较。输出链路不增加校验，`id`、`created` 和 `index` 仍可省略。

| 生成已确认成功时的计数证据（从上往下匹配） | 收据的 `tokens` |
|---|---|
| 独立用量分片早到、重复（即使数值相同）、相互冲突，或流内两个非空字符串响应 ID 不同 | `unavailable`，`UPSTREAM_USAGE_INVALID`。不能取最后一个数或累加 |
| 无独立用量分片，或唯一的最终 `usage` 为 `null` | `unavailable`，`UPSTREAM_USAGE_ABSENT` |
| 最终报告缺项、类型或范围不合法、总数不符 | `unavailable`，`UPSTREAM_USAGE_INVALID` |
| 唯一的最终报告通过[现有校验](../../maas_platform/metering.py#L87) | `available`，原样记录输入、输出，保留真实零值 |

例如，先收到 `choices=[]` 且 `usage: null` 的分片，随后收到 `finish_reason=stop`、正常独立报告和 `[DONE]`。前一份已早到，后一份又构成重复，故收据为 `final`、`tokens.status=unavailable`、`UPSTREAM_USAGE_INVALID`。开启透传的客户端仍会在流末收到后一份 `usage`。**对账以收据为准。**

计数不可用时 `input_tokens`、`output_tokens` 和 `source` 均为 `null`，沿用[现有原因码](../api/openapi.yaml#L5345)。成功收据仍为 `final`。这套分片规则仅适用于 Chat。[Responses](../../maas_platform/responses_stream.py#L34) 继续以匹配的终态事件及其 `response.usage` 为准。非流式、OCR 和已有历史收据保持原口径。

## 4. 可选请求号关联

### 请求头与响应头

| 方向和字段 | 行为 |
|---|---|
| 同步请求 `X-Request-ID` | 可选，不用于幂等。由调用方提供，允许复用。同项目内按完整值精确匹配，区分大小写。希望单独找回一次调用时，建议每次发送前生成并保存新号 |
| 响应 `X-Request-ID` | [MaaS 为每次 HTTP 请求独立生成](../../maas_platform/api.py)，供服务端排障。下游查询时使用自己发出的值，不能用响应头覆盖它 |
| 请求 `Idempotency-Key` | 同步入口继续忽略该头，不据此关联或防重。异步沿用现有规则 |
| 请求 `X-Client-Request-Id`、正文 `request_id` | 本期均不作为用量查询的关联来源。OCR 快捷入口已有的备用幂等键规则保留 |

**禁止在请求头 `X-Request-ID` 中写入凭据、用户信息、订单明文或其他敏感内容。** 这是使用请求号的安全前提。提交时它在请求头中，按号查询时原值会出现在 URL 路径中，[边缘错误日志和外部代理](#查询路径与日志边界)可能记录该路径。请生成不含业务含义的随机标识，在下游自行保存它与订单的对应关系。若已有追踪号包含敏感内容，改用独立随机号，或省略此头并使用[现有对账方式](#现有查询和对账)。

**关联只接受一个合规的头值。** 头名忽略大小写。按 [Starlette 的多值读取方式](https://github.com/encode/starlette/blob/0.46.2/starlette/datastructures.py#L480-L491)调用 `request.headers.getlist('x-request-id')`，恰好一项时去掉首尾空格和水平制表符，再对整个值匹配 `[A-Za-z0-9][A-Za-z0-9._-]{0,127}`，无需 UUID。保留值的大小写。不能用只取首值的 `.get()` 判断唯一性。

缺失、空值、同名多头（即使值相同）、逗号合并值或其他格式不符时，跳过本次关联。仍按原规则解析、鉴权和受理，原推理接口不新增必填头，也不因请求号格式或重复头返回 422。代理若只保留其中一个值，应用无法还原多头情况。

**只认 MaaS 入口实际收到的下游请求号。** 代理丢弃该头时没有关联，改写后也无法用原号命中该次执行。代理自行补号时，MaaS 只能按收到的值判断，不能据此认定调用方知道这个号。入口缺号时不从响应号、收据 ID、任务 ID 或幂等键补造关联。

### 哪些执行会被关联

- **同步。** Chat Completions、Responses 的流式与非流式请求以及支持的同步单图请求均适用。在[同步受理](../../maas_platform/sync_ingress.py)创建 `sync_activity` 时关联本次执行。等待容量、受理前拒绝、事务回滚和内部探针均不建关联。相同请求号或相同正文不触发 `409`、复用结果或抑制派发。
- **旧兼容路由。** MaaS 的 `POST /gpustack/v1/chat/completions` 与 `POST /maas/v1/chat/completions` [共用处理函数](../../maas_platform/api.py#L190)，已受理且带有效 `X-Request-ID` 的调用同样建立 `sync` 关联。旧路由仍[仅支持非流式 OCR](../../maas_platform/sync_ingress.py#L277)，不开放生成式 Chat 或流式调用。查询统一走第 5 节的 MaaS 路径。
- **异步暂缓。** [标准任务](../api/README.md#异步任务提交)仍要求 `Idempotency-Key`。[快捷 OCR](../../maas_platform/api.py#L273) 仍在缺少显式键时依次选用首个 `X-Request-ID`、正文 `request_id` 或自动生成的键，保留超长备用键的原映射。异步入口不套用同步关联的头值检查，新建和复用均不写关联。

**保留异步调用的幂等行为。** 不为这项功能调整任务路由的头转发或代填规则。例如，快捷 OCR 原先依赖固定的正文 `request_id` 重试。若代理为每次重试代填不同的 `X-Request-ID`，备用键随之变化，可能重复建任务。重试仍按[现有说明](../api/CONSUMER-OCR.md#当前异步接口)使用相同的幂等键与请求内容。

### 同步调用示例

下游生成并保存 `trace_id` 后发起请求。下面通过 OpenAI Python SDK 传入请求头，示例关闭自动重试。只要请求再次执行成功，就可能再产生一张收据。

```python
from uuid import uuid4

# client 的 base_url 指向 MaaS 的 /maas/v1，model 为已授权模型。
trace_id = uuid4().hex  # 发送前由下游保存，查询时使用同一值。
stream = client.with_options(max_retries=0).chat.completions.create(
    model=model,
    messages=[{"role": "user", "content": "只回答 OK"}],
    stream=True,
    extra_headers={"X-Request-ID": trace_id},
)
```

## 5. 按请求号查询

`GET /maas/v1/usage-requests/{request_id}` 只查同一项目内的**同步执行**。路径段取调用方在同步推理时发送的有效 `X-Request-ID`。沿用 Bearer 鉴权，无需传 `source_type`、幂等键或原始输入。即使异步任务使用了相同的号，查询也只返回同步项。仅异步提交过这个号时，首页返回 `404 NOT_FOUND`。

项目由[服务凭据](SERVICE-ACCESS-POLICY.md#项目和服务凭据)确定。同项目换用有效凭据仍可查。请求号不授予权限，不提供项目内的最终用户隔离。查询不派发推理，不读结果文件，不要求原模型仍在售。[现有鉴权](../../maas_platform/auth.py#L78)仍可能访问 GPUStack 的 `/v1/models`，依赖不可用时按现有 503 处理。

**查询前确认请求号不含敏感内容。** 如果此前误用了敏感值，不要将它拼入 URL。改用已有收据 ID、任务 ID 或用量列表核对。`Cache-Control: no-store` 约束响应缓存，无法阻止代理记录请求行。

首页有匹配时返回 HTTP 200 和 `items[]`。每次同步执行占一项，包含 `source_type`、`model`、`created_at`、`status` 和 `usage`。`source_type` 固定为 `sync`，不返回 `task_id`。每项独立判定状态。

- 四态均返回 `model`，按[现有收据的模型名规则](#3-一张收据说明什么)展示。`final` 时与 `usage.model` 一致。同项目的来源记录缺失时返回 `unknown` 和 `model: null`。
- `created_at` 是这个请求号与该来源**首次建立关联**的 UTC 时间（ISO 8601）。不用于计算推理耗时或划分账期。
- 两个字段只辅助核查，同一时刻同一模型仍可能有多次执行。列表项不额外暴露同步执行标识或关联行号，最终收据保留原有 `source_id`。入账仍按 `usage.id` 去重。

| `status` | `usage` | 判定与处理 |
|---|---|---|
| `pending` | `null` | 已进入派发阶段，尚未到期且未取得最终事实。容量等待期间尚未建立关联 |
| `final` | 完整收据 | 执行成功且收据已提交。按 `usage.id` 记录用量。若 `tokens.status=unavailable`，按 token 计价时挂起核查 |
| `no_usage` | `null` | 已确认按契约不出收据。包括明确免计量的成功、确认未启动或已确认的拒绝或失败 |
| `unknown` | `null` | 执行结果无法确认、应有收据却缺失或证据冲突。挂起核查，不能推断为零用量或自动重发 |

四态以本次查询可见的事实为准。只有 `final` 返回收据。恢复或完成事务提交后，重查同一来源的状态可能变化。具体顺序见[同步判定矩阵](#同步判定矩阵)。

**查不到不等于未执行。** 查询首页无可见关联时返回 `404 NOT_FOUND`，跨项目同样处理。请求可能尚未受理、未传号、透传失败或早于启用时间。没有记录时不能断言执行失败、免计量或可安全重发。应用的查询响应使用 `Cache-Control: no-store`，服务或数据库异常按错误返回。

**同号多项。** 只支持可选的 `limit` 和 `cursor`，沿用[列表分页](../api/README.md#用量列表分页与对账)的响应格式。`limit` 默认 100，范围 1–500。按[关联表内部行号升序](#关联与提交)分页。游标绑定项目和请求号摘要，不含请求号原文。末页 `has_more=false`、`next_cursor=null`。

携带有效 `cursor` 翻页时，若游标之后没有可见记录，返回 HTTP 200 和 `{"items":[],"has_more":false,"next_cursor":null}`。

翻页期间可能有行号较小的事务较晚提交，或已读项的状态改变。刷新时从首页重查，不能把游标用于增量结算。

**不要给不同调用统一填固定常量。** 同号执行越多，定位最近一次调用需要翻过的历史页就越多。每次独立调用建议生成新随机号。

### 入口与应用错误

下表为新接口的实施要求，沿用[客户手册的分层约定](../api/README.md#模型详情)。当前[边缘主配置](../../deploy/maas/edge.nginx.conf#L16)尚未放行此路径。

| 处理位置 | 情形 | 结果 |
|---|---|---|
| 自管边缘 | 方法非 GET、路径不规范或请求号不符合单段格式 | 可先返回 404，未到达应用 |
| 自管边缘 | 查询串不符合白名单，如含未知参数 | 可先返回 400，未到达应用 |
| FastAPI 已匹配路由并进入校验 | 请求号格式不符、非法或错用游标、`limit` 越界、重复或未知参数 | `422 INPUT_INVALID`。按[现有列表](../../maas_platform/api.py#L322)遍历 `query_params.multi_items()` 检查参数名及重复项 |
| 应用查询 | 合法请求的首页无可见关联 | `404 NOT_FOUND`，含跨项目查询 |
| 认证或服务失败 | 凭据无效、认证依赖或数据库不可用 | 沿用既有 401、403 或 503 等错误，不能返回 `unknown` 或空页代替失败 |

新接口的成功和错误响应均须带 `Cache-Control: no-store`，包括首页 404、参数错误、鉴权失败与异常。覆盖[中间件和异常处理器](../../maas_platform/api.py#L119)及自管边缘对该接口的直接拒绝，不能只在返回列表时设置。

边缘拒绝可能没有应用的 JSON 错误体。先核对调用路径、方法和响应格式，不能把所有 404 都当成查无关联。

### 同号两次同步执行

假设下游两次发送 `X-Request-ID: 8ac274cde1524bf7ab296801b57d02f6`。第一次流式末包丢失，第二次改用另一模型，也已受理。请求 `GET /maas/v1/usage-requests/8ac274cde1524bf7ab296801b57d02f6` 可在一次响应中看到第一张完整收据和第二次执行的进度。

```json
{
  "items": [
    {
      "source_type": "sync",
      "model": "Qwen3.5-9B-FP8-POA",
      "created_at": "2026-12-23T02:59:55Z",
      "status": "final",
      "usage": {
        "id": "usage_sync_example1",
        "source_type": "sync",
        "source_id": "example1",
        "status": "final",
        "model": "Qwen3.5-9B-FP8-POA",
        "revision": "example-revision",
        "recorded_at": "2026-12-23T03:00:00Z",
        "tokens": {
          "status": "available",
          "input_tokens": 45,
          "output_tokens": 1,
          "source": "upstream_reported",
          "reason": null
        }
      }
    },
    {
      "source_type": "sync",
      "model": "Qwen4-35B-A3B-Lite-EDL",
      "created_at": "2026-12-23T03:00:02Z",
      "status": "pending",
      "usage": null
    }
  ],
  "has_more": false,
  "next_cursor": null
}
```

第二次也成功后，重新查询会得到两项 `final`，第二张收据有独立的 `id` 和 `source_id`。两次用量即使完全相同也应分别计入项目。下游不能按请求号、数组位置或相同的 token 数合并收据。若同号关联多个订单且归属不清，先核查再扣费。

### 现有查询和对账

| 已有线索 | 继续使用的接口 |
|---|---|
| 非流式成功响应的 `X-Usage-ID` 或账单收据 ID | `GET /maas/v1/usages/{usage_id}` 返回完整收据 |
| 异步任务 ID | `GET /maas/v1/tasks/{task_id}/usage` 保留，任务详情的 `usage` 也可用 |
| 无请求号、未收到收据 ID 或需要批量核对 | `GET /maas/v1/usages` 沿用时间、模型、来源筛选和游标分页，包含无号执行的最终收据 |

所有读取方式都按同一个收据 `id` 去重。无号且响应丢失时，列表仍能核对项目用量，但不足以唯一识别并发订单。现有列表和收据不加客户端请求号或入账序号。

### 对账时间和完整性

| 时间 | 来源与用途 |
|---|---|
| `items[].created_at` | 新查询的同步关联时间，只用于核对是哪次调用 |
| `usage.recorded_at` | [应用构造收据的 UTC 时刻](../../maas_platform/metering.py#L126)，早于最终提交。按收据时间归期时，统一用该字段换算到约定时区 |
| `ocr_usage_records.created_at` | [数据库收据事务开始时间](../../maas_platform/migrations/006_ocr_usage_records.sql#L8)。现有[列表查询](../../maas_platform/service.py#L236)按它过滤并以 `(created_at, id)` 升序分页，不单独返回该列 |

**拉取窗口和账期分别处理。** 例如，应用在 23:59:59.980 构造收据，数据库在次日 00:00:00.020 开始入账事务。收据会在次日的列表窗口中出现。先按收据 ID 去重保存，再按统一的账期规则归集或补记前期。不要按 `recorded_at` 再过滤拉取结果，也不要据此自行构造游标。MaaS 不替调用方确定商业账期、计价或扣费。

**时间分页有已知限制。** [#105 的并发复现](https://github.com/WTaoGitHub/cybercafe-maas/issues/105#issuecomment-7652113796)中，先开始的事务后提交，沿时间游标继续翻页漏读了该笔，重新全查仍可见。按重叠时段复查并按收据 ID 去重只能降低漏读风险。按号查询也只覆盖已建立的关联。本期暂缓连续入账序号和连续增量结算。

## 6. 存储与状态判定

### 关联与提交

**首版只关联同步执行。** 在业务库增加 `usage_request_links`，一条同步活动最多对应一行。单独保存关联可沿用内部行号分页，不向现有活动记录补发序号。表内不保存推理内容、请求号原文、计量状态、幂等键或收据副本。

| 字段或约束 | 用途 |
|---|---|
| `id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY` | 内部自增行号，确定翻页顺序。无需连续 |
| `project text NOT NULL`、`request_id_digest bytea NOT NULL` | 项目取自认证结果。采用下述[请求号摘要](#请求号摘要)，同项目同号允许多行 |
| `source_id text NOT NULL UNIQUE` | 写入本次 `sync_activity.token`，不建外键。每次同步受理有独立执行 ID，首版无需存来源类型，查询固定返回 `sync` |
| `created_at timestamptz NOT NULL DEFAULT clock_timestamp()` | [插入关联行的时间](https://www.postgresql.org/docs/16/functions-datetime.html#FUNCTIONS-DATETIME-CURRENT)，用于人工核对 |
| 查询索引 `(project, request_id_digest, id)` | 按项目和摘要等值筛选，续页用 `id > last_id`，按 `id ASC` 取 `limit + 1` 行。多出一行时用实际返回的最后一行生成游标 |

[序列](https://www.postgresql.org/docs/16/functions-sequence.html)在提交前分配，不能证明事务提交顺序。新游标只用于本次按号查询，须校验项目、请求号摘要和行号。不要从原用量列表复制只绑定筛选条件的游标，也不要在游标中编码执行 token 或原号。现有 `/usages` 游标不变。

**来源一致性。** 沿用[收据账本](../../maas_platform/migrations/006_ocr_usage_records.sql#L2)的做法，不用外键或级联删除绑定活动与关联的保留期，避免阻断回退期的来源清理。由[受理事务](#关联写入的事务点)保证同项目活动与关联一起提交。旧脚本单删活动会留下孤立关联，查询仍返回 `unknown`、`model: null`、`usage: null`。归档或清理须一并核对两表。

**保留期。** 首版关联与[收据账本](OCR-METERING.md#L33)均无自动过期时间（TTL）。受理后被上游拒绝、失败或结果未知的带号同步执行也保留关联。无号执行可以有收据但没有关联。按实际带号比例和失败率评估容量，后续统一规划保留和归档。结果文件过期不清除计量记录。

### 请求号摘要

采用**无密钥 SHA-256**。参考 [URL 任务锁](../../maas_platform/task_image_url.py#L17)的用途标识和长度前缀，给每段加上字节长度，避免项目名与请求号拼接后边界不清。首版固定以下编码，写入与查询共用同一函数。

```text
P(s) = uint32_be(len(UTF8(s))) || UTF8(s)
request_id_digest = SHA-256(P("maas-usage-request-v1") || P(project) || P(request_id))
```

`uint32_be` 是 4 字节无符号大端整数，`||` 表示字节串拼接。`project` 取认证后的项目标识。`request_id` 写入时取[校验后的头值](#请求头与响应头)，查询时只取原样匹配的规范路径段，区分大小写。用 `bytea` 保存完整 32 字节摘要，不截为锁键，也不将摘要用作凭据。

这只避免在关联表直接存原号。[摘要不保证匿名](https://www.ftc.gov/policy/advocacy-research/tech-at-ftc/2024/07/no-hashing-still-doesnt-make-your-data-anonymous)，短号和有规律的编号仍可能被猜出。必须遵守[请求号的安全前提](#请求头与响应头)。

不复用 [`MAAS_PEPPER_FILE` 对应的认证密钥](../../maas_platform/auth.py#L21)。现有 [HMAC-SHA256](../../maas_platform/auth.py#L58) 用于核验凭据。带密钥的摘要可降低仅泄露数据库时的猜测风险，但换密钥后同一请求号会得到新摘要，关联表又没有原值供重算。若采用该方案，需另行管理长期密钥、版本及跨版本查找和去重。当前方案无需新密钥，认证密钥轮换不影响历史关联。

### 查询入口校验

实施时同步修改[主配置](../../deploy/maas/edge.nginx.conf#L12)和[独立示例](../../deploy/maas/edge.nginx.conf.example#L19)。现有主配置的路径白名单和示例中的通用转发都不能替代以下规则。

1. 显式判断方法为 GET，拒绝 HEAD、POST 等其他方法。[Nginx 的 `limit_except GET`](https://nginx.org/en/docs/http/ngx_http_core_module.html#limit_except) 会同时允许 HEAD。
2. [Nginx 匹配路由前会规范化路径](https://nginx.org/en/docs/http/ngx_http_core_module.html#location)。原始路径或规范化路径指向此入口时，核对 `$request_uri` 去掉查询串后的路径和 `$uri`，两者都须为同一规范路径，且请求号完整匹配第 4 节的单段格式。拒绝路径中的 `%`、`//`、独立的 `.` 或 `..` 段、额外路径段和尾斜线，防止规范化后转入其他路由或从其他路径转入。合法号内的连续点如 `a..b` 仍允许。
3. 查询串可省略，仅放行 `limit`、`cursor`。路径字符限制不用于查询串。应用独立校验请求号、参数和游标绑定，按[入口与应用错误](#入口与应用错误)分别验收。
4. **边缘防缓存。** 原始路径或规范化路径等于 `/maas/v1/usage-requests` 或以该路径加 `/` 开头时，在 `server` 层用 `add_header Cache-Control $usage_cache_control always;`。变量仅对该范围取 `no-store`，其余为空。因 [`server` 级拒绝先于路由匹配](https://nginx.org/en/docs/http/ngx_http_rewrite_module.html)，不能只在 `location` 设置，也不能把 [`add_header`](https://nginx.org/en/docs/http/ngx_http_headers_module.html#add_header) 写入 `server` 级 `if`。如用 [`map`](https://nginx.org/en/docs/http/ngx_http_map_module.html#map)，放在 `http` 层。检查子级 `add_header` 是否覆盖继承。可只在专用查询 `location` 用 [`proxy_hide_header Cache-Control`](https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_hide_header) 去掉上游同名头，由边缘统一添加，不改其他接口。
5. **应用防缓存。** [中间件](../../maas_platform/api.py#L119)按请求路径的同一段边界设置 `no-store`，不依赖 `endpoint` 是否匹配，覆盖路由层的 404、405 和重定向。[通用异常处理器](../../maas_platform/api.py#L165)也须独立覆盖未经过中间件返回分支的 503。

### 查询路径与日志边界

**开放查询的条件是 MaaS 应用和自管边缘均关闭访问日志，应用诊断与异常输出通过脱敏验证。** 即使这些条件全部满足，完整查询路径仍可能出现在其他日志里。按产生记录的组件分别核验。

| 位置 | MaaS 可验证的要求与剩余风险 |
|---|---|
| MaaS 应用 | 关闭 Uvicorn 访问日志，启用 [E18 输出保护](MAAS-LOGGING.md#api-从启动到退出的日志保护)。诊断字段 `request_id` 只用[服务端生成的号](../../maas_platform/api.py#L120)。正常、拒绝及异常处理均不得输出下游请求号、完整路径、查询串、凭据或收据。保留白名单内的任务号与执行摘要 |
| MaaS 自管 Nginx | [主配置](../../deploy/maas/edge.nginx.conf#L3)设置 `access_log off`，同时保留 `error_log /dev/stderr warn`。[私网生成器](../../maas_platform/container_ingress.py#L6)只替换监听地址。[独立示例](../../deploy/maas/edge.nginx.conf.example#L4)只有 `server` 配置块，须检查上层继承和最终命中的 `location`，确保[访问日志](https://nginx.org/en/docs/http/ngx_http_log_module.html#access_log)确实关闭 |
| 边缘错误日志 | [错误日志级别](https://nginx.org/en/docs/ngx_core_module.html#error_log)独立于访问日志。上游超时、连接失败或访问规则拒绝时，Nginx [可能将请求行附入错误记录](https://github.com/nginx/nginx/blob/release-1.28.0/src/http/ngx_http_request.c#L3683-L3709)，包括请求号和查询串。不能仅凭 HTTP 状态码判断是否记录。限制错误日志及其采集副本的访问和留存，排障时不得转贴原始路径 |
| 公网及下游代理 | 日志配置由各代理维护方控制，正常访问或出错时都可能记录 URL。MaaS 无法保证这些日志不含请求号。下游应核查自己的代理和采集系统。若要求原号绝不进入 URL，使用[现有查询和对账](#现有查询和对账) |

[准生产 E18 发布记录](../../results/e18-phase4/LIVE.md#现役制品与回退)对应的 [`maas-core` 命令](../../deploy/maas/control-plane/stacks/maas-core/compose.yaml#L46)使用 `--no-access-log` 和[部署工厂](../../maas_platform/api_entry.py#L5)。[通用 Compose](../../deploy/maas/compose.yaml#L10)、[镜像默认命令](../../deploy/maas/Dockerfile#L14)和[基线清单](../../deploy/maas/control-plane/stacks/baseline-compose/compose.yaml#L66)均未包含这两项保护。[关闭访问日志](https://uvicorn.dev/settings/#logging)本身不覆盖异常输出。使用其他入口或回退版本时，须核对实际启动命令、[框架异常过滤](../../maas_platform/diagnostics.py#L402)及生效的 Nginx 配置，未通过时保持按号查询关闭。

### 关联写入的事务点

1. [同步入口](../../maas_platform/api.py#L190)在现有鉴权后按第 4 节提取请求号。将可空的请求号摘要作为独立参数传给准入流程。服务端 `request_id` 继续用于等待队列、诊断和响应。原号及摘要均不转发给模型，也不写入诊断字段。
2. [立即准入和排队轮询](../../maas_platform/sync_ingress.py#L176)均在 `SyncIngress._try_begin_dispatch()` 中，紧跟[非探针活动插入](../../maas_platform/sync_ingress.py#L163)，使用同一数据库连接写入有效号的关联。仅在受理事务确认提交后派发。无有效号时跳过关联写入，等待容量、受理前拒绝、内部探针和已回滚事务不留关联。
3. **区分头值不合规和数据库故障。** 前者不影响原请求。后者若导致受理失败，回滚本次事务，按既有服务故障契约处理，不转成 409 或 422。提交结果不明时不得假定已经回滚，不派发、不自动重发。查询和轮询不会新增执行或收据。
4. [异步受理](../../maas_platform/service.py#L134)及 [URL 预检](../../maas_platform/task_image_url.py#L51)保持原样。两次 `preflight()` 和 `_accept()` 的新建、复用分支都不写关联。快捷 OCR 仍可能把原号用作 `tasks.idempotency_key`，不得据此补造用量关联。

### 同步完成与免计量依据

**沿用现有完成事务。** 仅为 `sync_activity` 增加可空的 `usage_exempt_reason`。由同步适配器在完成时给出依据，适用于有号和无号调用。异步 `tasks`、`task_attempts`、`backend_activity` 的表结构、索引、恢复及结算流程均不变。

| 同步执行 | 完成事务要求 |
|---|---|
| 非探针、适用计量且成功 | 成功状态与一张有效收据同事务提交，`usage_exempt_reason=NULL`。计数缺失仍出收据 |
| 合法免计量的成功 | 仅当非探针 OCR 透传按原契约成功且[单图校验](../../maas_platform/metering.py#L134)不通过，写 `LEGACY_OCR_PASSTHROUGH`，无收据。按协议判断，覆盖两个 Chat 路由。有效空识别结果仍出单图收据 |
| 其他情况 | 失败、拒绝、未确认及探针均不写成功收据或豁免。历史行保持 `NULL`，不根据现有模型配置、成功事件或 `metering=None` 反推豁免 |

**[`finish()`](../../maas_platform/sync_ingress.py#L213) 先更新，再校验。** 仅当 `UPDATE … RETURNING` 实际返回一行，且该行是非探针成功时，才要求收据与合法免计量依据恰有一项。两者均缺或并存则抛错并回滚整笔事务。内部结果在提交确认后显式区分三种情况。

| 结果 | 含义与处理 |
|---|---|
| `committed` | 更新一行并提交，未触发下述围栏。业务是否成功仍按原协议判断 |
| `fenced` | 本次更新触发[未启动围栏](../../maas_platform/migrations/017_execution_scope.sql#L22)，转为 `RESOLVED`，沿用 `EXECUTION_NOT_STARTED` |
| `not_updated` | 正常结束但更新零行。对已完成活动[重复调用](../../tests/maas/test_integration.py#L831)即使两项都没传，也不报错、不补写事件或收据 |

**调用方显式判断结果，不能按布尔值判断。** 只有业务成功且本次返回 `committed`，才能发布[非流式成功及适用的 `X-Usage-ID`](../../maas_platform/sync_ingress.py#L387)、[Chat](../../maas_platform/chat_stream.py#L155) 的可选末尾用量块和 `[DONE]`，或 [Responses](../../maas_platform/responses_stream.py#L56) 的计量成功终态（含符合条件的截断）。原有失败和不计量的截断分支不变。

[回收先提交](../../maas_platform/service.py#L753)时，旧保护模式可能已写成 `COMPLETED/outcome=UNKNOWN`。此时迟到的收尾更新零行，复查 `state=UNKNOWN` 也查不到，仍不能发布成功。受保护的 `UNKNOWN` 继续[抛出 `UNKNOWN_BACKEND_ACTIVITY`](../../tests/maas/test_execution_scope_integration.py#L163)。回滚或提交结果不明也走异常路径，均不折算为 `not_updated`。拟返回成功却未获 `committed` 时，未开流按既有错误契约返回，已开流无法改写 HTTP 状态，仅在仍可写时发送原协议错误，禁止成功尾帧和自动重试。已发送的正文和 `finish_reason` 不代表提交完成。

[迁移 024](../../maas_platform/migrations/024_record_only_unknown.sql#L9)在 `gpustack_routed=true` 或 `maintenance.record_unknown_only=true` 时保护已落库的 `UNKNOWN` 活动。只读查询按截止时间推断的 `unknown` 不会改变数据库状态。

### 单页读取与一致性检查

**一页使用同一快照和一个时间 `T`。** [业务事务封装](../../maas_platform/db.py#L21)沿用数据库默认隔离级别。准生产为 [READ COMMITTED](https://www.postgresql.org/docs/16/transaction-iso.html#XACT-READ-COMMITTED)，同一事务内两次查询可能读到不同提交。优先用一条 SQL 先分页选关联，再左连接同项目的 `sync_activity` 与[最终收据](../../maas_platform/migrations/006_ocr_usage_records.sql)，限定 `source_type='sync'` 和相同 `source_id`，保留没有收据的来源。整页仅取一次 `T = statement_timestamp()`。若拆成多条语句，读取前显式启用 `REPEATABLE READ READ ONLY`，复用首次取得的 `T`。

查询不执行 `expire_sync()`、`recover()`、重派、补账或任何业务写入。先检查一致性，再按矩阵从上到下取首个匹配项。

- 从 `sync_activity.model` 取模型，沿用[现有映射](../../maas_platform/model_ids.py#L68)分别处理外层和嵌套的收据。`external_record()` 只转换当前对象的顶层字段。
- 关联缺少同项目活动、引用探针、收据来源或内部模型与活动不符、未成功却有收据或豁免、收据与豁免并存、豁免不合法，统一返回 `unknown` 和 `usage=null`。不能据此越权读取其他项目的来源。
- 保留旧部署的未启动证据判断。对于不完整的历史记录，直接按 `unknown` 处理，不增加历史恢复、补录或推断流程。

**同步 `RESOLVED` 的判定。** 只有证据能证明从未授权 GPU 启动，才可以排除这次执行。对已应用[未启动保护](../../maas_platform/migrations/017_execution_scope.sql#L17)和[首次进入未知状态的时间记录](../../maas_platform/migrations/018_execution_runtime.sql#L26)的记录，须同时满足 `execution_guard=true`、`guard_scope IS NOT NULL`、`guard_conflict=false`，且 `gpu_uuid`、`gpu_instance`、`gpu_finished_at`、`unknown_since` 均为空。保护逻辑在写入 `unknown_since` 前直接关闭未启动的派发。

[人工消警](../../maas_platform/maintenance.py#L83)或[确认原进程终止](../../maas_platform/runtime_recovery.py#L121)只能证明执行已停。曾进入 `UNKNOWN` 后再转为 `RESOLVED`、仅有自由文本说明或历史证据不全，都不能证明未启动。[GPUStack 原生路由](../../maas_platform/migrations/024_record_only_unknown.sql#L9)保留已写入的 `UNKNOWN`，查询无需等待消警。

### 同步判定矩阵

| 顺序 | `sync_activity` 与收据 | 计量状态 |
|---|---|---|
| 1 | `COMPLETED` 且 `outcome=SUCCEEDED`，已提交有效收据 | `final` |
| 2 | `DISPATCHING` 且 `outcome IS NULL`，`deadline > T` | `pending` |
| 3 | `DISPATCHING` 且 `deadline <= T`，无论 `gpu_finished_at` 是否为空 | `unknown` |
| 4 | `COMPLETED` 且 `outcome=SUCCEEDED`，无收据，有合法透传豁免 | `no_usage` |
| 5 | `COMPLETED` 且 `outcome=SUCCEEDED`，无收据且无豁免 | `unknown` |
| 6 | `COMPLETED` 且 `outcome=REJECTED`，已确认拒绝或失败 | `no_usage` |
| 7 | `RESOLVED` 且符合上述未启动条件 | `no_usage` |
| 8 | 其余情况，包括 `state=UNKNOWN`、`COMPLETED` 但 `outcome=UNKNOWN`、其他 `RESOLVED` | `unknown` |

[执行器会定期回收](../../maas_platform/worker.py#L195)，但查询可能早于回收事务。即使 GPU 已结束，[过期处理](../../maas_platform/service.py#L753)仍会将业务结果记为 `outcome=UNKNOWN`。因此到期即停止返回 `pending`。若并发完成事务随后成功提交，重查按已提交事实判定。

## 7. 切换、回退和验收

### 实施与切换

1. **固定现有契约。** 以[当前 OpenAPI](../api/openapi.yaml)、SDK 示例、同步及异步集成测试为基线。先验证流式计数、同步成功提交与账期边界。对比现有请求、响应、头、错误、流式分片及原查询结果，旧客户端无需适配。新增查询随实施补充 OpenAPI、手册与示例。同步澄清[列表时间窗口](../../scripts/api/export_openapi.py#L2090)与[流式响应分片](../api/openapi.yaml#L7240)的说明，区分输出透传和收据可信度检查，不收紧原接口的字段约束。
2. **准备配套制品。** [能力快照](../../maas_platform/model_snapshot.py#L14)包含 API、同步入口及流式处理等协议文件的摘要。直接复用旧快照可能导致[启动失败](../../results/e18-phase4/LIVE.md#首次失败与修正)。使用候选镜像内的[模型发布工具](../../scripts/maas/publish_models.py#L205)按原目录和发布历史生成匹配的名称文件、能力快照与发布清单。保留旧组合，切换前实际启动候选 API，验证模型可见性、授权与模型名映射。
3. **应用增量迁移。** 仅新增同步关联表及其约束、索引和 `sync_activity.usage_exempt_reason` 可空列。旧程序可继续写入，历史行不回填。按[现有部署流程](../../deploy/maas/control-plane/stacks/maas-core/README.md)暂停、排空、切换并验证。只关联启用后实际受理的同步请求，不从日志、幂等键、旧收据或历史执行反推请求号。
4. **单独切换客户入口。** [私网客户代理](../../deploy/maas/CONTAINER-HTTP.md#网络与配置)由 `maas-consumer-private.service` 独立管理。保留旧配置，按[查询入口校验](#查询入口校验)更新两份模板，用 `render_private_consumer_nginx` 渲染实际私网配置，在实际镜像和监听条件下执行 `nginx -t`。先验证应用，再放行新路径。从允许的客户网络用合成号请求和查询，核对无号调用、项目授权、旧路由及日志边界。禁止扩大原有网络可达范围。

**回退。** 先关闭新增查询并恢复旧私网配置。按[原机回退流程](../../deploy/maas/control-plane/stacks/maas-core/README.md#原机回退)成套恢复镜像、配置、模型名、能力快照及清单。保留增量表列、已提交关联和收据，记录启停时间及未采集区间，不补造数据。回退后复查原有接口、授权、日志及计量，并确认新增查询已关闭。

### 验收清单

| 验收场景 | 预期结果 |
|---|---|
| 不传号和格式兼容 | MaaS Chat 和 Responses 覆盖流式、非流式。另测[新旧 Chat 路由的非流式 OCR](../../tests/maas/test_metering_integration.py#L177)，带有效号均可查，旧路由拒绝的生成式或流式请求不建关联。缺失、空、多个同名头或格式超限均不因新规则拒绝推理。只传 `Idempotency-Key` 或 `X-Client-Request-Id` 时也不建立关联。原收据和列表可查 |
| 同名头与快捷 OCR | 直连及经代理分别测首尾空格和制表符、同名同值、同名异值、首值为空和逗号合并。按应用可见值判定，记录代理是否丢弃或覆盖。快捷入口缺显式键时，超长值、含冒号值或多头可能仍按原逻辑复用任务，不因备用键可用而补关联 |
| 摘要一致性 | 覆盖多字节项目名、拼接内容相同但字段边界不同、大小写不同和认证密钥轮换。核对写入与按路径查询的摘要一致、跨项目隔离、同项目历史可查，关联表只存完整 32 字节摘要 |
| 查询拒绝 | 两份边缘配置均测 GET、HEAD、POST、编码路径、重复斜线、独立点段、规范化进出路由、合法 `a..b`、多余路径段及未知参数。核对边缘 404/400、直连应用命中路由后的 422 与合法无关联的 404。覆盖重复参数、越界和错用游标 |
| 透传与隔离 | 用合成号测试大小写、单字符、128 字符和代理丢头。响应独立生成服务端请求号。换同项目授权凭据可查，撤销凭据拒绝，跨项目不可见 |
| 应用与边缘访问日志 | 以实际发布和回退命令在隔离环境验证。使用非敏感合成标记覆盖正常查询、鉴权拒绝、未命中、非法输入和应用异常。应用及自管边缘均无访问记录。应用标准输出、标准错误和采集副本不得出现下游标记、完整查询路径、查询串、凭据或收据 |
| 边缘错误日志与外部代理 | 在隔离环境模拟上游连接失败、超时和方法拒绝，分别核查 Nginx 错误日志是否包含合成标记及其留存范围。报告只记录场景和命中情况。外部代理不在验收范围内，不承诺其日志已脱敏。交付说明必须提示路径风险，不用某次未命中推断全链路无记录 |
| 同步不防重 | 同号同内容、同号不同内容、同号且幂等键也相同均按独立请求处理。并发受理 N 次且均成功并适用计量，应有 N 个来源和 N 张收据。重查不新增执行或收据 |
| 异步兼容 | 标准任务仍要求显式键，快捷 OCR 保持备用键顺序。覆盖新建、同键复用、异内容冲突、[图片 URL](../../tests/maas/test_url_tasks_integration.py#L36)和[文档 URL](../../tests/maas/test_document_tasks_integration.py#L95)的两次预检。固定显式键换号仍复用原任务，不新增执行、收据或关联。任务详情和两个单笔收据接口结果一致，`PP-OCRv4` 仍显示 `ocr.default` |
| 同号跨接口 | 同号仅用于任务时按号查询首页 404。有同步执行和异步任务时仅显示同步项，原 `/usages` 列表仍可按 `sync`、`task` 拉取两类收据 |
| 立即受理、等待和失败 | 直接派发与排队后派发均只关联一次。等待、准入拒绝、探针不建关联。有效号写入失败时事务回滚且不派发。提交结果不明不重发。验证现有 429、503 与 `retryable` 语义 |
| 流式计数 | 覆盖正常、无分片 ID、真实零值、缺失、部分字段、总数不符、提前、重复同值、重复冲突和 ID 冲突。普通分片带 `usage: null`、无用量键的空心跳不计次，非字符串 ID 不参与比较。早到 `null` 后再报有效值，收据仍为 `UPSTREAM_USAGE_INVALID`。分别开关 `include_usage`，校验[流式输出兼容](../../tests/maas/test_openapi_examples.py#L309)与收据计数，只有开启时透传最后一个独立用量分片。缺 `[DONE]` 不出 Chat 成功收据。Responses 独立验证正常、截断和失败 |
| 完成事务 | 成功路径的测试桩显式返回 `committed`。实际更新一行且为非探针成功时，收据和免计量依据同时缺失或并存均回滚。直接重复收尾返回 `not_updated`，探针不计量。分别模拟回滚、提交结果不明、响应丢失和回收先提交导致更新零行。非流式、Chat 流和 Responses 流未获确认均不发布成功或收据 ID。已提交后丢失响应仍可查到同一张收据，重复收尾不重复计量 |
| 四态与旧保护 | 逐行覆盖[同步矩阵](#同步判定矩阵)，验证截止前、等于截止时、截止后的判定及迟到提交后的刷新。覆盖[旧保护超时](../../tests/maas/test_deadline_recovery_integration.py#L192)、受保护的落库 `UNKNOWN`、人工消警、未启动证据和历史证据不足。两个 Chat 路由均测[成功透传免计量](../../tests/maas/test_openapi_examples.py#L874)与有效空识别出收据 |
| 只读与错误 | 覆盖首页无关联、跨项目、撤销凭据、鉴权上游不可用、数据库异常、模型下架、证据冲突。逐项核验 `no-store`，含边缘路由前 404、参数 400、代理 502/503、应用路由 404/405、鉴权和校验错误及异常 503。先查 404、受理后再查 200，旧路由缓存头不变。校验查询不回收、不重派、不写业务行 |
| 并发与分页 | 构造同号多次同步执行，用 `limit=1` 遍历静态集合不丢项、不重复。错误游标返回 422，有效游标后无记录返回 200 空列表。同页并发完成或越过截止时间仍用同一快照和时间。刷新从首页开始。所有 `final` 的 `usage` 与按收据 ID 读取的内容一致 |
| 账期与原接口 | 覆盖跨分钟、跨日和迟提交，按原列表时间窗口重叠拉取、按收据 ID 去重，核对无号收据。原列表筛选、游标、旧收据字段、文档逻辑页及计数均不变 |
| 容量与清理 | 对比无号、有号、热点同号的受理延迟、查询计划和索引增长。[专属压测项目清理](../../scripts/maas/runtime/endurance_24h_audit.py#L12)须兼容未建表的旧库，应用回退后仍用已适配的脚本。新表存在时先核验归属，再在同一事务内先删该项目的关联、后删来源。清理前后按项目直接统计关联，包含无收据和来源缺失的行，确认剩余为零。不更改正常业务的保留策略 |

本地兼容回归、隔离环境 GPUStack 实测、实际 MaaS 入口验收和回退演练分别记录。以上均为实施验收条件，本次仅更新设计与说明。
