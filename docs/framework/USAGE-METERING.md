# 模型服务用量设计

2026-12-23 · [E16 / #140](https://github.com/WTaoGitHub/cybercafe-maas/issues/140) · **设计提案，按请求号查询尚未实现或发布。** 已上线能力以[客户接口手册](../api/README.md#用量与收据)为准。

**下游可以用请求头 `X-Request-ID` 关联用量。同步请求不做幂等去重。** 按请求号查询时，MaaS 分页列出项目内关联的所有执行，逐项给出计量状态和已经入账的完整收据。即使只有一项也返回列表。

| 下游遇到的情况 | MaaS 如何处理 |
|---|---|
| 请求带号，响应丢失或流式输出中断 | 用发出时保存的请求号[查询计量状态](#5-按请求号查询)。查询不触发推理 |
| 两次同步请求使用同一个号 | 独立受理。两次都成功且适用计量就有两张收据，查询两项都能看到。按收据 `id` 去重 |
| 未携带请求号，或代理未透传 | 沿用原有准入和计量规则。该次执行没有请求号关联，仍可通过[现有接口](#现有查询和对账)核验收据 |
| 异步提交复用同一任务 | 沿用原有异步幂等规则。按任务计算一次用量，创建任务和重复查询都不另计量 |

## 1. YAGNI 审查

**采纳可选关联和只读查询。** 本期只新增一个查询接口。现有推理响应、用量列表、按收据 ID 和按任务 ID 查询的契约保持不变。下游自行决定订单归属、单价、扣款和退款。

| 依据 | 对决策的影响 |
|---|---|
| [服务接入约定](SERVICE-ACCESS-POLICY.md)和[部署决策](../../deploy/maas/MODEL-ONBOARDING.md#长期架构决策)规定一个业务项目、一套 MaaS、一个 PostgreSQL 任务库。同项目可以轮换服务密钥。 | 按凭据确定项目，复用业务库和原有事务。无需新增用户、按 API Key 分账或更改 GPU 部署 |
| 2026-12-22 准生产入口 5 分钟主动抽样中，24 次成功执行对应 24 张收据。公网端有 12 次同时发送 `X-Request-ID` 和 `Idempotency-Key`，MaaS 入口 24 次均未收到这两个头。 | 无号也必须正常计量。样本无法推断长期携带率。启用前需要用合成请求验证代理是否原样透传请求号 |
| [Qwen 验收](../../results/qwen4-parameters-20261216/MAAS.md#对账与清理)中 44 次用量完全相同。[长输出复测](../../results/qwen4-output-20261222/KC.md#统一公网入口)中两次公网返回 502，MaaS 随后执行成功。 | 响应丢失后，凭模型、时间和数量猜测订单容易出错。按下游发送前就知道的请求号查找，保留全部匹配项 |
| [同步入口](../../maas_platform/api.py)自行生成响应请求号，[同步活动](../../maas_platform/sync_ingress.py)按执行分配 ID。[现有约定](../api/README.md#用量与收据)允许同步重复执行。 | 下游可能复用同一追踪号。若把它作为唯一键，会误拒绝合法请求。响应号也可能随响应一起丢失 |
| [MaaS 边缘](../../deploy/maas/edge.nginx.conf#L3)关闭访问日志，保留警告及更严重的错误。[HTTP 规范](https://www.rfc-editor.org/rfc/rfc9110.html#section-17.9)指出服务器和代理可能记录目标 URI。 | **采纳分层验收。** 保留 GET 路径，要求请求号不含敏感内容。分开验证应用输出和边缘访问日志，明确[错误日志及外部代理的风险](#查询路径与日志边界)。新接口尚未发布，没有实际记录频率数据 |
| [异步受理](../../maas_platform/service.py)已有[项目内幂等约束](../../maas_platform/migrations/001_initial.sql)。[OCR 快捷入口](../api/CONSUMER-OCR.md#当前异步接口)允许多个来源提供幂等键。 | 保留现有任务契约，独立记录请求头关联。无法根据历史任务的最终键还原下游请求头 |
| [图片 URL](../../tests/maas/test_url_tasks_integration.py#L36)和[文档 URL](../../tests/maas/test_document_tasks_integration.py#L95)复用已有任务时无需重新下载。[两次预检](../../maas_platform/task_image_url.py#L51)均可直接返回，绕过 `_accept()`。 | **采纳预检命中时写关联。** 只在 `_accept()` 写入会漏掉复用时的新请求号。原任务和收据仍在，但下游无法用新号查到这笔执行。实际复用频率和新增写入延迟待测 |
| [网关实测](P0-GATEWAY.md)中一次 503 对应三次后端调用和一次网关请求。[十页文档样本](../../results/unlimited-ocr-2/20261207-real-maas-document-token-receipt/measurement.json)中一次请求的标准输入为 12,198 个 token，文档去重后为 9,045 个。 | 网关计数无法推导业务成功，普通输入计数也无法替代文档计数。保留模型适配器的校验和计量职责。 |
| [E16 测试库快照](ENHANCEMENTS.md#e16-success-metering)中两张事件表合计约 42 MB。改查业务表的一次分组查询由 6.53 ms 增至 9.43 ms。 | 事件表精简独立评审。先保持监控和清理工具可用，另按 #140 的同负载标准判断是否改成视图。 |

### 成本和替代路径

以下为一名熟悉项目的工程师基于[现有查询](../../maas_platform/service.py)、[收据表](../../maas_platform/migrations/006_ocr_usage_records.sql)和[入口规则](../../deploy/maas/edge.nginx.conf)的粗估，包含本地回归和隔离验收，不含下游改造与生产发布。

| 路径 | 估算与取舍 |
|---|---|
| 只保留现状 | 约半天更新说明。按已有收据或任务 ID 可核验，缺少响应时无法按下游请求号查找，列表也没有进行中的执行 |
| 在受理事务保存关联，复用执行和收据查询 | **本期采用。** 入口关联、同号多项、状态查询、权限与脱敏原估 3–5 人日。[四态判定](#6-存储与状态判定)补充两列免计量依据、全部尝试核查与回归，另估 1–2 人日。保留关联表原定索引，暂不为尝试查询加索引 |
| [前版方案](https://github.com/WTaoGitHub/cybercafe-maas/blob/82b49e096295361a529c283a1c1f1cb7228cb3dd/docs/framework/USAGE-METERING.md)中的同步防重、共享唯一调用号和连续入账序号 | 原估 8–13 人日，涉及受理冲突、旧键迁移和全量写入切换。本期暂缓，后续按[同步安全重试需求](https://github.com/WTaoGitHub/cybercafe-maas/issues/5)和下游结算需求分别评审 |

在上述入口关联工作中，[URL 预检](#关联写入的事务点)沿用现有短事务，含并发和失败回归粗估 0.5–1 人日。若将预检命中也改走[最终受理流程](../../maas_platform/service.py#L134)，需调整下载前后的参数和锁路径，粗估 1–2 人日，还会让旧任务复用等待全局维护锁。在 API 返回前另开事务补写也会留下任务已提交、关联尚未提交的窗口。

沿用 GET 路径时，复用 [E18 的应用保护](MAAS-LOGGING.md#api-从启动到退出的日志保护)，核对启动配置和分层日志粗估 0.5–1 人日。改用固定路径并在请求头传号，能避免原号进入 URI，但仍需核实代理透传与请求头日志。连同[入口规则](../../deploy/maas/edge.nginx.conf)、客户端和缓存隔离验证粗估 1–2 人日。本期保留现有设计，未要求下游改造代理。

## 2. 谁提供哪种事实

| 来源 | 可信范围 | 消费者 |
|---|---|---|
| GPUStack 原生 Usage | 网关记录的请求和 token 消耗，按日期、模型路由及 API Key 观察趋势 | 运维核查流量、重试和异常 |
| MaaS 请求号关联（新增） | 同一项目、同一下游请求号对应的同步执行或异步任务集合 | 按号定位来源，逐项查状态与收据 |
| MaaS 的 `ocr_usage_records` | 经模型校验且已提交的最终收据，覆盖生成模型和 OCR。沿用历史表名 | 下游按收据逐笔入账 |
| MaaS 的任务、同步活动和两张成功事件表 | 调用状态、探针、失败和运维成功数。合法免计量和部分历史成功可能没有收据 | 排障、监控和独立核验 |
| 下游的订单与计费记录 | 订单与执行的关联、计价单位、价格版本、扣费或挂起结果 | 下游业务 |

现役 GPUStack v2.2.3 可在 **Usage → Tokens** 查询，也可在管理侧调用 `GET /v2/usage/meta` 和 `POST /v2/usage/breakdown`。2026-12-18 只读核验中，12 月 16 日与 17 日按日相加共 2,383 次网关请求、36,911,206 个 token，与合查一致。按路由、密钥筛选和分页结果一致。这组汇总包含测试流量，不能据此推算客户账单。原生按配置时区和网关完成日汇总，起止日期均包含。上报不完整时[采集器可能补估 token](https://github.com/gpustack/gpustack/blob/v2.2.3/gpustack/server/metrics_collector.py#L170-L246)，[汇总接口](https://github.com/gpustack/gpustack/blob/v2.2.3/gpustack/routes/usage.py#L1026-L1090)无法逐条排除估算。v2.3.1 的[请求标识](https://github.com/gpustack/gpustack/blob/v2.3.1/gpustack/schemas/model_usage_details.py#L106-L124)也可能被回退请求共用。

因此推理仍只走 GPUStack 逻辑模型入口。MaaS 从该次推理响应读取真实用量，生成收据无需再查管理接口。下游只持有已登记的推理凭据。运维在异常时按同一时区、路由及相关新旧密钥核查差异，考虑探针、失败、原生直发和文档去重。差额不能补写个人用量，也不能触发自动扣费。

## 3. 一张收据说明什么

沿用[收据结构](../../maas_platform/metering.py)。`id` 是永久去重依据，`source_type + source_id` 标识唯一执行来源，库内的 `model + revision` 固定执行时的内部模型 ID 及版本。模型改名、下架和价格变动都不重写历史。结果文件过期不删除收据。

按 [#141](https://github.com/WTaoGitHub/cybercafe-maas/issues/141)，[两款 Qwen](../api/README.md#qwen-模型-id) 的用量筛选接受内部 ID 或当前对外 ID。API 返回的收据（包括历史收据）统一用当前对外 ID 展示 `model`，`revision`、收据 ID 和用量不变。

`source_type` 沿用现有的 `sync` 和 `task`。按请求号查询时无需传入该字段。

| `source_type` | 调用方式 | `source_id` |
|---|---|---|
| `sync` | 同步调用，包括流式和非流式请求 | 同步执行 ID |
| `task` | 异步提交，受理后通过任务 ID 查询结果 | 任务 ID，与 `task_id` 相同 |

Token 是模型处理输入和生成输出时使用的计数单位。不同模型的计量依据如下。

| 调用 | 何时出一张收据 | 可用数量与限制 |
|---|---|---|
| 生成模型的 Chat Completions | 合法响应，结束原因为 `stop` 或 `length`。流式还要收到 `[DONE]` | 上游 `prompt_tokens`、`completion_tokens` 分别记为输入、输出 |
| Responses | `completed`，或[现有适用模型](../../maas_platform/responses_connector.py)明确因 `max_output_tokens` 而 `incomplete`。流式须收到匹配的终态事件 | 读取 `input_tokens`、`output_tokens`。保留客户端原始截断状态 |
| 单图 OCR | 已校验为单张图片，结果有效，包括有效空结果 | `successful_images=1`。有真实报告时可同时披露 token |
| 文档 OCR | 整份任务成功，页数通过校验 | `successful_pages` 记录逻辑页数。token 只认 `usage.document_tokens`，内部重叠窗口、渲染图和重试不累加 |
| 旧版 Chat OCR 透传未通过单图计量校验、本地非计量适配器 | 允许业务成功但不出收据，成功时记录[免计量依据](#免计量依据) | 保留原有成功事件，不能按事件数推算图片或 token 用量 |
| 被拒绝、失败、取消、探针、执行情况未知 | 无成功收据。未确认执行结果记为 `UNKNOWN` | 已消耗算力也不推算客户用量。不得因缺收据盲目重发 |

计量按模型适配器选取一条规则。Chat 入口传入单图 OCR 时只适用 OCR 规则。两种生成协议都按[上游实际报告](../api/RESPONSES.md#用量截断与重试)取值，图片和缓存已包含在输入中，思考已包含在输出中。

`final` 表示 MaaS 已验证执行结果并提交收据，客户端可能丢失最后一包。下游如需按实际交付收费，应另核对自己的交付记录。HTTP 200、业务状态 `SUCCEEDED`、收到部分文本或单独看到 `usage` 均不足以证明收据已经提交。

**区分真实零值、不可用和未出收据。** 输入、输出必须成对为有效非负整数，校验标准用量时，若有总量则必须等于两者之和。文档计数独立校验，不与含重叠窗口的标准总量比较。真实上报的 0 有效。缺失或无效时保留成功收据并写 `tokens.status=unavailable`、原因及两个 `null`。若价目表要求 token，下游挂起核查。若按页收费且页数有效，可用页数。单价从下游价目表选取，同一张收据不能因同时披露页数和 token 就默认收两次。暂不支持缓存折扣、推理 token 分价等需要独立明细的价格规则。

## 4. 可选请求号关联

### 请求头与响应头

| 方向和字段 | 行为 |
|---|---|
| 请求 `X-Request-ID` | 可选。由下游提供，允许复用。同项目内按完整值精确匹配，区分大小写。希望单独找回一次调用时，建议每次发送前生成并保存新号 |
| 响应 `X-Request-ID` | [MaaS 为每次 HTTP 请求独立生成](../../maas_platform/api.py)，供服务端排障。下游查询时使用自己发出的值，不能用响应头覆盖它 |
| 请求 `Idempotency-Key` | 同步入口继续忽略该头，不据此关联或防重。异步沿用现有规则 |
| 请求 `X-Client-Request-Id`、正文 `request_id` | 本期均不作为用量查询的关联来源。OCR 快捷入口已有的备用幂等键规则保留 |

**禁止在请求头 `X-Request-ID` 中写入凭据、用户信息、订单明文或其他敏感内容。** 这是使用请求号的安全前提。提交时它在请求头中，按号查询时原值会出现在 URL 路径中，[边缘错误日志和外部代理](#查询路径与日志边界)可能记录该路径。请生成不含业务含义的随机标识，在下游自行保存它与订单的对应关系。若已有追踪号包含敏感内容，改用独立随机号，或省略此头并使用[现有对账方式](#现有查询和对账)。

为让请求号可直接用作单段路径，首版建议沿用[边缘入口](../../deploy/maas/edge.nginx.conf)已有的标识格式 `[A-Za-z0-9][A-Za-z0-9._-]{0,127}`，无需 UUID。头名忽略大小写，取一个去除首尾 HTTP 空白的值。缺失、空值、多个同名头或格式不支持时，跳过此次关联，不因关联规则拒绝原请求。仍执行现有的 HTTP 解析、鉴权和业务校验。字符校验无法识别业务含义，下游在发送前就须满足上述要求。

**只认 MaaS 入口实际收到的下游请求号。** 代理丢弃该头时没有关联，改写后也无法用原号命中该次执行。缺号时不从响应号、收据 ID、任务 ID 或幂等键补造关联。

### 哪些执行会被关联

- **同步。** Chat Completions、Responses 的流式与非流式请求以及支持的同步单图请求均适用。在[同步受理](../../maas_platform/sync_ingress.py)创建 `sync_activity` 时关联本次执行。等待容量、受理前拒绝、事务回滚和内部探针均不建关联。相同请求号或相同正文不触发 `409`、复用结果或抑制派发。
- **异步。** [标准任务](../api/README.md#异步任务提交)仍要求 1–128 字符的 `Idempotency-Key`。[OCR 快捷入口](../api/CONSUMER-OCR.md#当前异步接口)缺少此头时仍依次使用 `X-Request-ID`、正文 `request_id` 或自动生成的键。因此在该入口，同号仍可能复用原任务或触发原有的内容冲突。
- **任务复用。** 新建任务返回 202，[复用已有任务](../../maas_platform/task_submission.py#L12)返回 200。两种情况都在[返回该任务的事务](#关联写入的事务点)内关联本次有效请求号，包括图片和文档 URL 在下载前直接复用的情况。同号同任务只保留一条关联。提交冲突时不新增关联。异步内部重试、查询和下载也不另计量。

例如，首次提交携带请求号 A，随后保持同一显式 `Idempotency-Key` 和相同请求内容，仅将请求号换为 B。两次提交成功后，A 和 B 都能查到同一任务，任务成功计量后也都能查到同一张收据。首次未带号时只有 B 可查。[快捷 OCR](../../maas_platform/api.py#L273) 若省略显式幂等键，更换请求号可能同时换掉幂等键，从而新建任务。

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

`GET /maas/v1/usage-requests/{request_id}` 中的 `request_id` 是**推理或任务提交时的请求头值**。沿用 Bearer 鉴权，按凭据所属项目只读查询。无需传 `source_type`、幂等键或原始输入。查询不重新派发推理，不读取结果文件。模型下架、凭据在同项目内轮换或结果文件过期后，获授权的调用方仍可核验。

**查询前确认请求号不含敏感内容。** 如果此前误用了敏感值，不要将它拼入 URL。改用已有收据 ID、任务 ID 或用量列表核对。`Cache-Control: no-store` 约束响应缓存，无法阻止代理记录请求行。

首个页面有匹配时返回 HTTP 200 和 `items[]`。每个同步执行或异步任务各占一项，包含 `source_type`、`status` 和 `usage`。`task` 项另含 `task_id`，与最终收据的 `source_id` 相同。每项独立判定状态，不能用一个总状态概括同号的多次调用。

| `status` | `usage` | 判定与处理 |
|---|---|---|
| `pending` | `null` | 已受理，仍在执行、排队、等待重试或取消中。稍后再查 |
| `final` | 完整收据 | 执行成功且收据已提交。可直接按 `usage.id` 入账。即使 `tokens.status=unavailable` 仍有收据，按 token 计价时需核查 |
| `no_usage` | `null` | 已确认按契约不出收据。包括明确免计量的成功、确认未启动，以及无未决执行的确认失败或取消 |
| `unknown` | `null` | 执行结果无法确认、应有收据却缺失或证据冲突。挂起核查，不能推断为零用量或自动重发 |

四态以本次查询可见的事实为准。只有 `final` 返回收据。恢复或完成事务提交后，重查同一来源的状态可能变化。具体顺序见[同步判定矩阵](#同步判定矩阵)和[异步判定矩阵](#异步判定矩阵)。

**查不到不等于未执行。** 查询首页无可见关联时返回 `404 NOT_FOUND`，跨项目同样处理。请求可能尚未受理、未传号、透传失败或早于启用时间。没有记录时不能断言执行失败、免计量或可安全重发。所有查询响应使用 `Cache-Control: no-store`，服务或数据库异常按错误返回。

**同号多项。** 只支持 `limit` 和 `cursor` 两个可选参数，沿用[列表分页](../api/README.md#用量列表分页与对账)格式。`limit` 默认 100，范围 1–500。按关联创建时间和内部唯一行号升序分页。游标绑定项目和请求号，不含请求号原文。应用对不合规的请求号、非法或错用游标、超出范围、重复或未知的参数返回 422。末页 `has_more=false`、`next_cursor=null`。翻页期间可能有新关联提交，刷新状态时从首页重查。游标只用于本次检索。

### 同号两次同步执行

假设下游两次发送 `X-Request-ID: 8ac274cde1524bf7ab296801b57d02f6`。第一次流式末包丢失，第二次也已受理。请求 `GET /maas/v1/usage-requests/8ac274cde1524bf7ab296801b57d02f6` 可在一次响应中看到第一张完整收据和第二次执行的进度。

```json
{
  "items": [
    {
      "source_type": "sync",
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
    {"source_type": "sync", "status": "pending", "usage": null}
  ],
  "has_more": false,
  "next_cursor": null
}
```

第二次也成功后，重新查询会得到两项 `final`，第二张收据有独立的 `id` 和 `source_id`。两次用量即使完全相同也应分别计入项目。下游不能按请求号、数组位置或相同的 token 数合并收据。若同号关联多个订单且归属不清，先核查再扣费。

### 异步任务

创建任务时传入 `X-Request-ID: 4ea92ddac25148a0b3349ceaa735bd67`，即使受理响应丢失，仍可通过 `GET /maas/v1/usage-requests/4ea92ddac25148a0b3349ceaa735bd67` 查回任务 ID。任务成功并提交收据后，同一接口直接返回该任务的完整收据。

```json
{
  "items": [
    {
      "source_type": "task",
      "task_id": "task_example",
      "status": "final",
      "usage": {
        "id": "usage_task_task_example",
        "source_type": "task",
        "source_id": "task_example",
        "status": "final",
        "model": "PP-OCRv4",
        "revision": "example-revision",
        "recorded_at": "2026-12-23T03:01:00Z",
        "successful_images": 1,
        "tokens": {
          "status": "unavailable",
          "input_tokens": null,
          "output_tokens": null,
          "source": null,
          "reason": "UPSTREAM_USAGE_ABSENT"
        }
      }
    }
  ],
  "has_more": false,
  "next_cursor": null
}
```

### 现有查询和对账

| 已有线索 | 继续使用的接口 |
|---|---|
| 非流式成功响应的 `X-Usage-ID` 或账单收据 ID | `GET /maas/v1/usages/{usage_id}` 返回完整收据 |
| 异步任务 ID | `GET /maas/v1/tasks/{task_id}/usage` 保留，任务详情的 `usage` 也可用 |
| 无请求号、未收到收据 ID 或需要批量核对 | `GET /maas/v1/usages` 沿用时间、模型、来源筛选和游标分页，包含无号执行的最终收据 |

所有读取方式都按同一个收据 `id` 去重。无号且响应丢失时，列表仍能核对项目用量，但不足以唯一识别并发订单。现有列表和收据不加客户端请求号或入账序号。

**时间分页有已知限制。** [#105 的并发复现](https://github.com/WTaoGitHub/cybercafe-maas/issues/105#issuecomment-7652113796)中，先开始的事务后提交，沿时间游标继续翻页漏读了该笔，重新全查仍可见。按重叠时段复查并按收据 ID 去重只能降低漏读风险。按号查询也只覆盖已建立的关联。本期不承诺连续增量结算。

## 6. 存储与状态判定

### 关联与提交

**关联只用于定位执行。** 在现有业务库增加 `usage_request_links`，记录 `project`、下游请求号摘要、`source_type`、`source_id`、关联创建时间和内部行号。对 `(project, request_id_digest, source_type, source_id)` 建唯一约束，避免同一请求号重复关联同一来源。允许同一请求号对应多次执行，也允许不同请求号关联同一任务。按项目、摘要、创建时间和行号建立查询索引。同步来源为 `sync_activity.token`，异步来源为 `tasks.id`。

1. **写入关联。** 在[确定本次执行或任务的事务](#关联写入的事务点)内完成。无号请求跳过关联写入。关联表不保存计量状态、推理内容、幂等键或收据副本。
2. **提交用量。** 除探针外，新版写入成功终态时须在同一事务内写入一张收据或一项免计量依据，两者互斥。应计量却未能写入收据时回滚。确认提交后再返回非流式成功或发送 [Chat](../../maas_platform/chat_stream.py) 和 [Responses](../../maas_platform/responses_stream.py) 的流式成功终态。迟到结果不得覆盖已确定的事实。
3. **权限与存储。** 项目始终由认证信息确定，请求号本身不授予权限。调用方自填的请求号不透传给推理引擎。写入和查询用相同规则计算包含项目的请求号摘要。`usage_request_links` 只保存摘要，不保存原号。这一约束仅适用于关联表。[快捷 OCR 未显式指定幂等键](../../maas_platform/api.py#L273)时，原号可能作为备用键写入 [`tasks.idempotency_key`](../../maas_platform/service.py#L165)。跳过用量关联不会改变这条规则。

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

按第 4 节提取下游请求号，单独传递可选摘要。[标准任务和快捷 OCR](../../maas_platform/api.py#L245) 经 `submit_task()` 传入 [`TaskService.submit()`](../../maas_platform/service.py#L94)，分流到 `submit_url()` 或 `_accept()`。用量关联不改变任务正文、[请求指纹](../../maas_platform/service.py#L125)、幂等键选取或服务端诊断请求号。以下三处使用同一套插入逻辑，传入当前事务的连接和已确定的来源。每次提交只走其中一个写入分支。

| 事务位置 | 写入时机与来源 | 必须保留的行为 |
|---|---|---|
| 同步 [`SyncIngress._try_begin_dispatch()`](../../maas_platform/sync_ingress.py#L163) | 插入非探针 `sync_activity` 后，在同一事务中关联 `sync + token` | 等待容量、拒绝和探针均不关联。事务未确认提交不得派发 |
| 异步 [`TaskService._accept()`](../../maas_platform/service.py#L134) | [复用分支](../../maas_platform/service.py#L139)在返回前关联 `task + old.id`。[新建分支](../../maas_platform/service.py#L164)在任务插入后关联 `task + row.id` | 覆盖非 URL 输入和 URL 下载校验后的最终受理。保留现有维护行锁及幂等复查，复用不创建新文件、任务或收据 |
| 异步 URL [`submit_url()` 内的 `preflight()`](../../maas_platform/task_image_url.py#L51) | [取得下载槽前](../../maas_platform/task_image_url.py#L61)和[取得下载槽后](../../maas_platform/task_image_url.py#L64)各有一次独立预检事务。任一次确认复用，都在该事务内关联 `task + old.id`，提交后直接返回 200 | 适用于 `image_url` 和 `document_url`。命中即停止，不再下载、不调用 `_accept()`。未命中不写关联，两次均未命中才下载并进入最终受理 |

**复用与冲突。** 两个异步路径都先用 [`existing_submission()`](../../maas_platform/task_submission.py#L12) 核验项目、幂等键和请求指纹，沿用旧版默认参数的兼容判断。[冻结新受理期间](../../deploy/maas/TASK-CUTOVER.md#冻结检查排空和恢复受理)仍允许复用并关联原任务。同键异内容、同键正在准备、冻结拒绝新任务、下载失败或最终校验未通过，均不为本次提交新增关联。

**预检的写入和锁。** 现有 `preflight()` 只执行查询，[业务事务](../../maas_platform/db.py#L21)未设置为只读。仅在命中旧任务且带有效请求号时尝试插入关联。因为任务已经存在，预检不修改任务、配额或冻结状态，无需对 `maintenance(id=1)` 执行 `FOR UPDATE`。所有入口沿用关联表的唯一约束，使用 `ON CONFLICT (project, request_id_digest, source_type, source_id) DO NOTHING`，同号并发复用保留原行和排序，异号各自关联。无需额外索引。

首次预检命中不占[下载槽](../../maas_platform/task_image_url.py#L24)，即下载并发名额。第二次预检已占用下载槽，并发插入相同关联可能等待另一事务结束，延长槽位占用。预检写入沿用业务事务的 5 秒锁等待上限，返回或异常退出时释放已取得的槽。未命中的预检在联网前结束，网络等待期间不持有业务事务、全局维护行锁或文件生命周期锁。

**失败处理。** 有效号的关联写入失败时回滚本次事务，不返回成功，不从预检转入下载。复用失败不影响既有任务、收据及先前关联。若提交结果不明，返回错误，不推断事务已回滚。异步调用方可用原幂等键、相同内容和原请求号重新确认，仍按上述路径复用或受理。同步请求不自动重发。

### 免计量依据

在 `sync_activity` 和 `tasks` 各增加一个可空的内部字段 `usage_exempt_reason`。因为异步任务以后可能通过幂等复用关联到新的请求号，即使首次请求未带号，适配器也要在执行时按下表判断。字段不对外返回，不保存请求或结果原文。

| 字段值 | 写入条件 |
|---|---|
| `LEGACY_OCR_PASSTHROUGH` | 仅限同步旧版 Chat OCR。按[原透传契约](OCR-METERING.md)成功返回，但[本次请求与结果](../../maas_platform/metering.py#L134)不满足 `single_image_ocr()`。有效空识别结果仍出单图收据 |
| `NON_METERED_ADAPTER` | 仅限异步任务由[本地适配器](../../maas_platform/adapters.py#L104) `mock` 或 `local.sha256` 成功完成。[GPUStack OCR 适配器](../../maas_platform/worker.py#L143)成功时仍须生成收据 |
| `NULL` | 默认值，没有明确豁免。已有收据、未成功、探针及未记录依据的历史行均保留空值 |

同一 OCR 模型可以处理可计量单图和免计量透传，两者都可能[写入成功事件](../../maas_platform/sync_ingress.py#L226)。因此不能从 `metering=None`、收据缺失、成功事件、模型名或当前驱动配置反推豁免。应计量的成功执行缺少 token 时仍按第 3 节生成收据。复用旧任务只新增关联，不补写依据或收据。

### 共用判定规则

每页在同一数据库快照中读取。先按项目和请求号分页取关联，再按项目、来源类型和来源 ID 左连接业务记录与[最终收据](../../maas_platform/migrations/006_ocr_usage_records.sql)，保留无收据的来源。整页使用同一个数据库时间 `T = statement_timestamp()`。查询不执行 `expire_sync()`、`recover()`、重派或补账，四态仅在读取时计算。

先检查关联和收据的一致性，再按对应矩阵**从上到下取首个匹配项**。无可见关联按第 5 节处理。有关联但出现以下任一冲突时，该项直接返回 `unknown` 和 `usage=null`。

- 找不到同项目的业务来源，或已有收据与项目、执行来源或第 3 节的收据契约不符。
- 尚未达到成功终态却有收据或豁免，收据与豁免并存，或豁免原因不适用于该来源。

早期尝试结果未知与任务后来成功取得收据可以同时成立，按任务成功处理。

**两类活动的 `RESOLVED` 共用一条规则。** 只有证据能证明从未授权 GPU 启动，才可以排除这次执行。对已应用[未启动保护](../../maas_platform/migrations/017_execution_scope.sql#L17)和[首次进入未知状态的时间记录](../../maas_platform/migrations/018_execution_runtime.sql#L26)的记录，须同时满足 `execution_guard=true`、`guard_scope IS NOT NULL`、`guard_conflict=false`，且 `gpu_uuid`、`gpu_instance`、`gpu_finished_at`、`unknown_since` 均为空。保护逻辑在写入 `unknown_since` 前直接关闭未启动的派发。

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

### 异步判定矩阵

每个任务返回一项。租约是执行器持有本次尝试的有效期限，由 `lease_until` 表示。先看任务是否已有收据或仍可继续处理，只有终态无收据时才需要[核查全部尝试](#异步任务的全部尝试)。

| 顺序 | `tasks`、收据与尝试记录 | 计量状态 |
|---|---|---|
| 1 | `SUCCEEDED` 且已提交有效任务收据，即使早期尝试为 `UNKNOWN` | `final` |
| 2 | `QUEUED` 或 `RETRY_WAIT`，且 `deadline > T`，包括等待重试的早期未知执行 | `pending` |
| 3 | `RUNNING` 或 `CANCEL_REQUESTED`，当前 `token` 匹配本次尝试，`deadline > T` 且 `lease_until > T` | `pending` |
| 4 | 其他非终态，包括已过期或已失去租约、尚未完成恢复的任务。恢复后若重新进入有效的 `RETRY_WAIT`，重查按第 2 行判断 | `unknown` |
| 5 | 终态无收据，任一尝试结果未确认、结果丢失或证据不完整 | `unknown` |
| 6 | `SUCCEEDED`，无收据，有合法本地适配器豁免 | `no_usage` |
| 7 | `SUCCEEDED`，无收据且无豁免 | `unknown` |
| 8 | `FAILED` 或 `CANCELLED`，确认从未尝试，或所有尝试都已确认不产生收据 | `no_usage` |
| 9 | 其他情况 | `unknown` |

### 异步任务的全部尝试

1. 只对当前页需核查的任务，按 `task_attempts.task_id = tasks.id` 读取全部尝试，再以 `backend_activity.token = task_attempts.token` 左连接后端活动并核对任务归属。保留未派发的尝试和零次尝试的任务。不能沿用[任务详情](../../maas_platform/service.py#L278)的 `a.attempt = t.attempts` 条件。
2. 尝试编号应完整覆盖 1 到 `tasks.attempts`，不能缺行或归属冲突。仅在 `tasks.attempts=0` 且确无尝试记录时认定从未尝试。证据不全或冲突时判 `unknown`。
3. 同时检查任务和每次尝试的 `error_code`、尝试状态及活动证据。取消、超时或后一次失败可能覆盖任务错误码。用 `EXISTS` 或按任务聚合判断是否存在未确认尝试，避免展开尝试改变分页、重复返回任务或重复计量。
4. 复用 [`task_attempts(task_id, attempt)` 唯一索引](../../maas_platform/migrations/001_initial.sql#L25)的首列和 [`backend_activity(token)` 主键](../../maas_platform/migrations/002_backend_activity.sql#L2)。**暂不新增 `backend_activity(task_id)` 索引**，也不为免计量字段建索引。用代表性数据验证执行计划后再评估。

| 终态无收据时发现的证据 | 如何判断 |
|---|---|
| 后端为 `UNKNOWN`、仍为 `DISPATCHING`、`RESOLVED` 但缺少未启动证据，或存在授权冲突 | 该次未确认，整项 `unknown` |
| `UNKNOWN_BACKEND_ACTIVITY`、`RESULT_NOT_COMMITTED` 或 `BACKEND_RESULT_UNAVAILABLE` | 整项 `unknown`。[恢复过程](../../maas_platform/service.py#L715)可能只知道后端已完成，[后端完成记录](../../maas_platform/ocr_connector.py#L195)可以早于业务结果校验 |
| `RESOLVED` 满足共用未启动条件 | 该次未启动，继续检查其余尝试。`EXECUTION_NOT_STARTED` 可能[被取消或超时覆盖](../../maas_platform/service.py#L691)，单凭错误码也不足以证明未启动 |
| 后端 `COMPLETED`，同时有明确业务拒绝、确认失败或取消，且无结果丢失证据 | 该次不产生收据，继续检查其余尝试。单独的 `COMPLETED` 只说明后端结束 |
| 无后端活动，已确认派发前失败或取消、[未派发就退回队列](../../maas_platform/service.py#L519)的 `DEFERRED`，或确认属于合法本地执行 | 继续检查其余尝试。`DEFERRED` 不消耗重试预算，不能按 `max_attempts` 截断查询 |
| 其余无法确认的情况 | 整项 `unknown`，不能从缺少活动行推断免计量 |

`LEASE_EXPIRED` 和 `DEADLINE_EXCEEDED` 只说明超时。以[同为超时失败的两个任务](../../tests/maas/test_deadline_recovery_integration.py#L99)为例，排队到期且从未派发的任务为 `no_usage`，派发后失联且活动仍为 `UNKNOWN` 的任务为 `unknown`。

## 7. 切换、回退和验收

先建关联表及原定约束和索引，为两张来源表增加可空的 `usage_exempt_reason`，旧版本写入时保持 `NULL`。所有受理入口和执行器均能按新规则提交后再开放查询。同步更新 [FastAPI](../../maas_platform/api.py)、[边缘白名单](../../deploy/maas/edge.nginx.conf)和[配置模板](../../deploy/maas/edge.nginx.conf.example)，只放行规范路径的 GET 和分页参数。实施时更新客户手册、OpenAPI 和示例。发布前验证真实调用链路是否原样转发请求号，并确认下游能访问查询入口。

仅为启用后实际收到的请求建立关联。禁止从旧收据、日志、任务幂等键推测历史请求号。结果文件过期不删除关联、免计量依据和收据。回退时先关闭新增查询，再回退受理入口和执行器，保留新增字段、已提交数据和全部旧接口。记录未采集关联的时段，不补造关联、豁免或用量。

| 验收场景 | 预期结果 |
|---|---|
| 不传号和格式兼容 | 两个同步接口覆盖流式、非流式，另测单图。缺失、空、多个同名头或格式超限均不因新规则拒绝推理。只传 `Idempotency-Key` 或 `X-Client-Request-Id` 时也不建立关联。原收据和列表可查 |
| 透传与隔离 | 用合成号测试大小写、单字符、128 字符和代理丢头。响应独立生成服务端请求号。换同项目授权凭据可查，撤销凭据拒绝，跨项目不可见 |
| 应用与边缘访问日志 | 以实际发布和回退命令在隔离环境验证。使用非敏感合成标记覆盖正常查询、鉴权拒绝、未命中、非法输入和应用异常。应用及自管边缘均无访问记录。应用标准输出、标准错误和采集副本不得出现下游标记、完整查询路径、查询串、凭据或收据 |
| 边缘错误日志与外部代理 | 在隔离环境模拟上游连接失败、超时和方法拒绝，分别核查 Nginx 错误日志是否包含合成标记及其留存范围。报告只记录场景和命中情况。外部代理由维护方核实，未核实则标为未知。交付说明必须提示路径风险，不用某次未命中推断全链路无记录 |
| 同步不防重 | 同号同内容、同号不同内容、同号且幂等键也相同均按独立请求处理。并发受理 N 次且均成功并适用计量，应有 N 个来源和 N 张收据。重查不新增执行或收据 |
| 异步兼容 | 标准任务仍校验必填键，快捷 OCR 保留备用键顺序。同号同任务仅一项，异号复用任务查到同一收据。不同任务可同号。冲突不新增关联。任务内部重试、结果过期不改变收据 |
| URL 预检复用 | 覆盖标准图片、文档和快捷 OCR。固定显式幂等键与正文，分别构造首次预检命中、两次预检间另一事务提交后第二次命中。换号复用返回 200，两个号均查到原任务和同一张最终收据。复用请求不访问源站，任务、输入文件、推理和收据均不增加 |
| URL 并发与拒绝 | 覆盖同号并发只留一行、首次无号后带号复用、无有效号跳过写入、[冻结期间复用与拒绝](../../tests/maas/test_url_tasks_integration.py#L144)、409 冲突或准备中、下载失败和[下载后复查失败](../../tests/maas/test_url_tasks_integration.py#L91)。被拒请求不得新增关联 |
| URL 事务与锁 | 在两次预检命中和最终受理的新建、复用分支分别模拟写入失败和提交结果不明，验证原键同号重试能查到唯一关联。核对预检命中不等待维护行锁、第二次命中或失败释放下载槽、[网络等待不阻塞维护和文件操作](../../tests/maas/test_url_tasks_integration.py#L73)。对比无号、同号和换号复用延迟及槽位占用 |
| 只读与故障 | 逐行覆盖两张矩阵。首次无关联为 404，未受理不留关联。模拟断流、响应丢失、收据写入失败回滚、提交结果不明及冲突数据。只有 `final` 带收据。查询前后业务行不变，不派发、不回收 |
| 同步超时与完成竞争 | 暂缓回收，分别在截止前、等于截止和截止后查询。验证 `pending → unknown`，覆盖 [GPU 已结束和未结束](../../tests/maas/test_deadline_recovery_integration.py#L192)。若完成事务先于回收成功提交，重查为 `final` |
| 免计量与缺失收据 | 同模型验证[旧版透传](../../tests/maas/test_openapi_examples.py#L874)免计量与有效空结果生成收据。覆盖两种本地适配器、无号任务后续关联、复用旧任务和新旧版本混写。排除未决尝试后，成功无收据且有合法依据为 `no_usage`，缺依据或豁免与收据并存为 `unknown` |
| 未启动与消警 | 同步和异步均覆盖未获授权即关闭、曾进入未知后消警和证据不足。终态无收据且无其他未决尝试时，仅第一种为 `no_usage`，包括取消或超时覆盖未启动错误码的情形。原生路由下验证已记录的 `UNKNOWN` 保持不变 |
| 异步多次尝试 | 首次 `UNKNOWN` 后等待重试为 `pending`，[重试成功](../../tests/maas/test_document_tasks_integration.py#L511)仅一项 `final` 和一张收据。后续明确失败、退回队列后取消或运行中取消到终态均为 `unknown`。对照无早期未知时的[确认取消与结果未提交](../../tests/maas/test_document_tasks_integration.py#L586)，分别为 `no_usage` 和 `unknown` |
| 异步期限与查询开销 | 覆盖未派发即超时、派发后失联、租约到期尚未恢复、恢复后重新排队。以零次、多次和多次 `DEFERRED` 的任务混合分页，核对任务数、游标与收据唯一性。用代表性数据执行 `EXPLAIN (ANALYZE, BUFFERS)`，记录实际访问行数与耗时 |
| 同号混合与分页 | 同号关联同步和异步。用 `limit=1` 遍历静态集合，不丢项、不重复。换号或跨项目复用游标被拒绝。新提交或更新状态后从首页刷新。所有 `final` 的 `usage` 与按收据 ID 读取的内容一致 |
| 计量和发布 | 对照独立调用清单核对 token、真实零值、缺量、图片和逻辑页数，探针不入账。对比关联启用前后的写入延迟、索引增长和热点请求号查询，验证旧接口和回退 |

本地 PostgreSQL 并发回归、隔离环境 GPUStack 实测、下游联调和发布结果分别记录。以上为验收条件，本次只更新设计。
