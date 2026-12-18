# 模型服务用量设计：给下游逐笔对账

2026-12-18 · [E16 / #140](https://github.com/WTaoGitHub/cybercafe-maas/issues/140) · [同步去重 / #5](https://github.com/WTaoGitHub/cybercafe-maas/issues/5) · **设计提案，未实现、未发布**。已上线能力以[客户接口手册](../api/README.md#用量与收据)为准。

**一次符合计量条件的模型调用产生一张最终收据。** 下游先把调用号和自己的订单关联，随后按收据 ID 只入账一次。MaaS 提供数量和依据，下游决定给谁计费、使用哪份价目表、何时扣款和如何退款。

例如一个订单先做一次文档识别，再做两次文本生成。下游记三个调用号。识别请求超时后，先用原调用号查询受理情况。两次生成即使提示词完全相同，也各用一个新号。全部成功时应收到三张收据，重复拉取仍只登记三笔。

## 1. YAGNI 审查

**采纳单项目计量重设计。** 优先补齐调用关联、重复提交保护和连续对账。保留现行成功标准和客户收据，表结构精简单独评审。

| 依据 | 对决策的影响 |
|---|---|
| [服务接入约定](SERVICE-ACCESS-POLICY.md)和[部署决策](../../deploy/maas/MODEL-ONBOARDING.md#长期架构决策)规定一个业务项目、一套 MaaS、一个 PostgreSQL 任务库。同一项目可轮换服务密钥，另有技术探针。 | API Key 只用于认证和访问控制。项目来自受控绑定，调用方无需传项目或最终用户。复用现有库和事务，无需按 Key 分账、复制用户体系或引入消息队列。 |
| [Qwen 客户入口验收](../../results/qwen4-parameters-20261216/MAAS.md#对账与清理)的 48 次成功中，24 次流式均无 `X-Usage-ID`，44 次用量完全相同。验收曾借助内部日志关联。 | 仅凭模型、时间、数量会匹配到多笔。调用号必须在发送前就由下游持有，才能覆盖连响应头都未收到的情况。 |
| [异步任务唯一约束](../../maas_platform/migrations/001_initial.sql)只覆盖任务表。[同步准入](../../maas_platform/sync_ingress.py)和[异步受理](../../maas_platform/service.py)共用同一业务库和准入锁。 | 两张表各自去重仍可能让同一调用号对应两次执行，按号查账会有歧义。采纳项目内统一登记，同步和异步共享一个唯一约束。 |
| [#105 的 PostgreSQL 复现](https://github.com/WTaoGitHub/cybercafe-maas/issues/105#issuecomment-7652113796)中，A 先开事务，B、C 先提交。读过 B 再让 A 提交，下一页只有 C。全查仍能看到 A。 | 时间分页适合检索。将最后读到的时间当成永久进度会漏掉迟提交收据。重叠重扫能缓解，无法证明覆盖任意延迟。没有线上漏账率或金额损失统计。 |
| [现有用量列表](../../maas_platform/service.py)已按凭据所属项目读取最终收据，[客户入口](../../deploy/maas/edge.nginx.conf)已放行该路径。 | **采纳统一列表方案。** 两种读取共用鉴权、收据格式和入口。两种方案都要实现入账序号和并发保障，扩展列表只需额外校验两组参数互斥，省去维护独立路由及其入口规则。 |
| [OCR 快捷入口](../api/CONSUMER-OCR.md#当前异步接口)缺少显式调用号时可使用备用键。[任务表](../../maas_platform/migrations/001_initial.sql)只保存最终键，无法据此确认来源。 | **采纳同步和异步统一返回调用号。** 在共享登记表记录调用号来源，下游可直接关联订单，也能避免将备用键误作业务调用号。 |
| [网关实测](P0-GATEWAY.md)中一次 503 对应三次后端调用和一次网关请求。[十页文档样本](../../results/unlimited-ocr-2/20261207-real-maas-document-token-receipt/measurement.json)中一次请求的标准输入为 12,198 个 token，文档去重后为 9,045 个。 | 网关计数无法推导业务成功，普通输入计数也无法替代文档计数。保留模型适配器的校验和计量职责。 |
| [E16 测试库快照](ENHANCEMENTS.md#e16-success-metering)中两张事件表合计约 42 MB。改查业务表的一次分组查询由 6.53 ms 增至 9.43 ms。 | 删表解决不了前两项对账问题。先保持监控和清理工具可用，另按 #140 的同负载标准判断是否改成视图。 |

### 成本和替代路径

以下为一名熟悉本项目的工程师的粗估，含开发、本地回归和隔离验收，不含下游改造、排期或生产发布。以已有[异步幂等](../../maas_platform/task_submission.py)、[流式收尾](../../maas_platform/chat_stream.py)和[现有查询](../../maas_platform/service.py)为起点。

| 路径 | 代价和风险 | 取舍 |
|---|---|---|
| 维持现状，停用自动重试、重扫时间窗 | 约半天整理接入说明。无法可靠关联无响应的并发调用，也缺少完整性保证 | 过渡期使用 |
| 同步、异步分别去重，查询时合并两表 | 省去共享登记表和历史键迁移，但每个入口都要在同一把锁内检查两张表。遗漏任一写入路径就可能重复受理 | 不采纳。仅合并查询无法阻止重复执行 |
| 在现有数据库统一登记调用号，增加状态查询和增量读取 | 同步去重约 3–5 人日，接入异步受理、迁移旧键和跨入口并发验证约 1–2 人日，增量与切换约 2–3 人日，故障和 SDK 联合验收约 2–3 人日 | 推荐，共约 8–13 人日。沿用现有 GPU、网络入口和推理链路，切换时须防止旧程序绕过登记 |
| 改造上游或建设独立计量服务 | 预计至少数周。仍须把 MaaS 校验结果、异步终态和页数可靠传到另一套存储，处理跨系统提交、历史迁移和版本升级 | 当前单库已能原子提交，缺少另建系统的收益。[E8](ENHANCEMENTS.md#e8-231-interaction-boundary)也限制改写 GPUStack 内部组件 |

## 2. 谁提供哪种事实

| 来源 | 可信范围 | 消费者 |
|---|---|---|
| GPUStack 原生 Usage | 网关记录的请求和 token 消耗，按日期、模型路由及 API Key 观察趋势 | 运维核查流量、重试和异常 |
| MaaS 的 `usage_requests`（新增） | 项目内一个调用号对应一次同步执行或一个异步任务 | 受理时防重，查询时定位执行来源 |
| MaaS 的 `ocr_usage_records` | 经模型校验且已提交的最终收据，覆盖生成模型和 OCR。沿用历史表名 | 下游按收据逐笔入账 |
| MaaS 的任务、同步活动和两张成功事件表 | 调用状态、探针、失败和运维成功数。历史成功可能没有收据 | 排障、监控和独立核验 |
| 下游的订单与计费记录 | 调用号归属、计价单位、价格版本、扣费或挂起结果 | 下游业务 |

现役 GPUStack v2.2.3 可在 **Usage → Tokens** 查询，也可在管理侧调用 `GET /v2/usage/meta` 和 `POST /v2/usage/breakdown`。2026-12-18 只读核验中，12 月 16 日与 17 日按日相加共 2,383 次网关请求、36,911,206 个 token，与合查一致。按路由、密钥筛选和分页结果一致。这组汇总包含测试流量，不能据此推算客户账单。原生按配置时区和网关完成日汇总，起止日期均包含。上报不完整时[采集器可能补估 token](https://github.com/gpustack/gpustack/blob/v2.2.3/gpustack/server/metrics_collector.py#L170-L246)，[汇总接口](https://github.com/gpustack/gpustack/blob/v2.2.3/gpustack/routes/usage.py#L1026-L1090)无法逐条排除估算。v2.3.1 的[请求标识](https://github.com/gpustack/gpustack/blob/v2.3.1/gpustack/schemas/model_usage_details.py#L106-L124)也可能被回退请求共用。

因此推理仍只走 GPUStack 逻辑模型入口。MaaS 从该次推理响应读取真实用量，生成收据无需再查管理接口。下游只持有已登记的推理凭据。运维在异常时按同一时区、路由及相关新旧密钥核查差异，考虑探针、失败、原生直发和文档去重。差额不能补写个人用量，也不能触发自动扣费。

## 3. 一张收据说明什么

沿用[收据结构](../../maas_platform/metering.py)。`id` 是永久去重依据，`source_type + source_id` 标识唯一执行来源，库内的 `model + revision` 固定执行时的内部模型 ID 及版本。模型改名、下架和价格变动都不重写历史。结果文件过期不删除收据。

按 [#141](https://github.com/WTaoGitHub/cybercafe-maas/issues/141)，[两款 Qwen](../api/README.md#qwen-模型-id) 的用量筛选接受内部 ID 或当前对外 ID。API 返回的收据（包括历史收据）统一用当前对外 ID 展示 `model`，`revision`、收据 ID 和用量不变。

`source_type` 表示调用方式。按调用号查询的响应、收据、用量列表筛选和增量对账统一使用以下两个值。按调用号查询时无需传入该字段。

| `source_type` | 调用方式 | `source_id` |
|---|---|---|
| `sync` | 同步调用，包括流式和非流式请求 | 同步执行 ID |
| `async` | 异步提交，受理后通过任务 ID 查询结果 | 任务 ID，与 `task_id` 相同 |

Token 是模型处理输入和生成输出时使用的计数单位。不同模型的计量依据如下。

| 调用 | 何时出一张收据 | 可用数量与限制 |
|---|---|---|
| 生成模型的 Chat Completions | 合法响应，结束原因为 `stop` 或 `length`。流式还要收到 `[DONE]` | 上游 `prompt_tokens`、`completion_tokens` 分别记为输入、输出 |
| Responses | `completed`，或[现有适用模型](../../maas_platform/responses_connector.py)明确因 `max_output_tokens` 而 `incomplete`。流式须收到匹配的终态事件 | 读取 `input_tokens`、`output_tokens`。保留客户端原始截断状态 |
| 单图 OCR | 已校验为单张图片，结果有效，包括有效空结果 | `successful_images=1`。有真实报告时可同时披露 token |
| 文档 OCR | 整份任务成功，页数通过校验 | `successful_pages` 记录逻辑页数。token 只认 `usage.document_tokens`，内部重叠窗口、渲染图和重试不累加 |
| 被拒绝、失败、取消、探针、执行情况未知 | 无成功收据。未确认执行结果记为 `UNKNOWN` | 已消耗算力也不推算客户用量。不得因缺收据盲目重发 |

计量按模型适配器选取一条规则。Chat 入口传入单图 OCR 时只适用 OCR 规则。两种生成协议都按[上游实际报告](../api/RESPONSES.md#用量截断与重试)取值，图片和缓存已包含在输入中，思考已包含在输出中。

成功指 MaaS 已验证执行结果并提交收据，客户端可能丢失最后一包。下游如需按实际交付收费，应另核对自己的交付记录。HTTP 200、收到部分文本或单独看到 `usage` 均不足以证明收据已经提交。

**区分真实零值、不可用和未出收据。** 输入、输出必须成对为有效非负整数，校验标准用量时，若有总量则必须等于两者之和。文档计数独立校验，不与含重叠窗口的标准总量比较。真实上报的 0 有效。缺失或无效时保留成功收据并写 `tokens.status=unavailable`、原因及两个 `null`。若价目表要求 token，下游挂起核查。若按页收费且页数有效，可用页数。单价从下游价目表选取，同一张收据不能因同时披露页数和 token 就默认收两次。暂不支持缓存折扣、推理 token 分价等需要独立明细的价格规则。

## 4. 发送前先关联调用

**`client_request_id` 在项目内全局唯一。** 同步调用（含流式）和异步任务共用这一约束。切换模型、协议、调用方式或同项目的 API Key 都不能把已登记的调用号用于另一次调用。项目由 MaaS 根据凭据确定。

下游为每次独立调用生成随机小写 UUIDv4，先持久化调用号、订单关联和计价版本，再通过 `Idempotency-Key` 发送。一个订单可以有多次调用，每次用新号。重试同一次调用必须沿用原号和原请求。避免将用户信息、订单明文或 API Key 写入调用号。

| 入口 | 调用号关联的执行来源 |
|---|---|
| 同步 Chat、Responses，含流式和支持的同步单图请求 | 该次同步执行 |
| 异步 `/maas/v1/tasks` 和 `/maas/v1/ocr` | 该次提交创建的任务。`task_id` 用于查询任务和获取结果，受理响应丢失时可凭调用号查回。对账可直接用调用号关联订单 |

服务密钥轮换后，只要新凭据仍获授权且属于原项目，就能继续核对。探针走现有独立身份。新接入使用 `X-Request-ID` 诊断，非流式的 `X-Usage-ID` 继续指向已提交收据。流式开头不预告成功，不插入自定义流事件。

### 通过 OpenAI SDK 发送调用号

下游可用 [OpenAI Python SDK 的扩展请求头](https://github.com/openai/openai-python#undocumented-request-params)传递调用号。示例显式关闭[自动重试](https://github.com/openai/openai-python#retries)，由接入方先处理状态。当前服务尚未实现同步去重，不能只靠传这个头获得保证。

```python
# client 的 base_url 指向 MaaS 的 /maas/v1。call_id 已由下游持久化。
stream = client.with_options(max_retries=0).chat.completions.create(
    model="Qwen3.5-9B-FP8-POA",
    messages=[{"role": "user", "content": "请用一句话介绍黄山。"}],
    stream=True,
    extra_headers={"Idempotency-Key": call_id},
)
```

### 按调用号一次查回计量状态和完整收据

`GET /maas/v1/usage-requests/{client_request_id}` 是同步和异步共用的查询入口。除 Bearer 凭据外，下游只传发起时保存的调用号。路径和查询参数都不含 `source_type`。MaaS 校验凭据，按 `(project, client_request_id)` 读取登记记录，在同一数据库快照中按登记的调用方式和来源 ID 查询执行状态与收据。响应使用 `Cache-Control: no-store`。

每个 HTTP 200 响应都含顶层 `source_type`、`status` 和 `usage`。已入账时直接返回完整收据，`usage.source_type` 与顶层一致，按 `usage.id` 去重，无需再次请求。异步响应另含 `task_id`，返回的是该任务执行产生的用量，创建任务本身不另计量。同步响应省略 `task_id`。

| `status` | `usage` | 下游处理 |
|---|---|---|
| `final` | 完整收据 | 检查计价所需单位。即使 `usage.tokens.status=unavailable`，仍返回收据，按 token 计价时挂起核查 |
| `pending` | `null` | 已登记，尚未确认终态。稍后按原调用号再查 |
| `no_usage` | `null` | 已确认结束，按契约无成功收据。此调用不扣款 |
| `unknown` | `null` | 执行结果无法确认，挂起核查。仅有资源释放或迟到的上报不能转成成功 |

调用号不符合小写标准 UUIDv4 格式时返回 HTTP 422。没有可见登记记录时返回 HTTP 404，沿用现有错误格式。请求可能尚未完成受理，不能据此判定失败、免费或安全换键。鉴权和服务故障仍返回对应错误。

查询只读，无需重传输入、重新校验当前模型可用性或创建任务。原 POST 可能因模型下架被拒绝，也可能在从未受理时创建新任务，只在确实仍需提交时按[原契约](../../maas_platform/task_submission.py)使用。

**同步示例。** 流式末包丢失后，调用 `GET /maas/v1/usage-requests/8c1576e5-95bc-4a90-a18a-73c8b36650fb`。若已入账，响应如下。

```json
{
  "source_type": "sync",
  "status": "final",
  "usage": {
    "id": "usage_sync_example",
    "source_type": "sync",
    "source_id": "example",
    "status": "final",
    "model": "Qwen3.5-9B-FP8-POA",
    "revision": "example-revision",
    "recorded_at": "2026-12-18T03:00:00Z",
    "tokens": {
      "status": "available",
      "input_tokens": 45,
      "output_tokens": 1,
      "source": "upstream_reported",
      "reason": null
    }
  }
}
```

**异步示例。** 受理响应丢失后，调用 `GET /maas/v1/usage-requests/8c1576e5-95bc-4a90-a18a-73c8b36650fc`。若任务仍在执行，返回 `{"source_type":"async","status":"pending","task_id":"task_example","usage":null}`。若已入账，同一接口直接返回任务 ID 和完整收据。

```json
{
  "source_type": "async",
  "status": "final",
  "task_id": "task_example",
  "usage": {
    "id": "usage_async_task_example",
    "source_type": "async",
    "source_id": "task_example",
    "status": "final",
    "model": "ocr.default",
    "revision": "example-revision",
    "recorded_at": "2026-12-18T03:01:00Z",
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
```

### 用量查询接口分工

| 下游场景 | 目标接口 | 返回内容 |
|---|---|---|
| 按调用号查计量进度 | 新增 `GET /maas/v1/usage-requests/{client_request_id}` | 调用方式、计量状态，已入账时附完整收据 |
| 凭账单上的收据 ID 核验用量 | 保留 `GET /maas/v1/usages/{usage_id}` | 直接返回完整收据，`usage_id` 即收据的 `id`。没有调用号的历史收据也能核验 |
| 人工检索和连续对账 | 扩展 [`GET /maas/v1/usages`](#5-连续对账) | 默认按时间检索，传入 `after_seq` 后按入账序号增量读取 |

**废弃 `GET /maas/v1/tasks/{task_id}/usage`。** 仅持有任务 ID 时，调用[任务详情](../api/README.md#任务查询与取消) `GET /maas/v1/tasks/{task_id}?include_result=false`，省略 [`usage_type`](../api/README.md#按计量类型查询仅任务详情)，从响应的 `usage` 读取完整收据。该查询跳过结果文件读取，文件过期后仍可核验收据。

任务详情的 `status` 表示任务状态。任务可见但没有最终收据时，旧接口返回 `404 USAGE_NOT_AVAILABLE`，任务详情返回 HTTP 200 和 `usage: null`。仅凭空值无法区分 `pending`、`no_usage` 和 `unknown`。需要判定计量状态时按调用号查询，不能将空值当作零用量。

### 防止同一次调用被重复派发

幂等指同一次调用重复提交也只受理一次。新增共享登记表 `usage_requests`，主键为 `(project, client_request_id)`。每行记录 `source_type` 和 `source_id`，同步指向 `sync_activity.token`，异步指向 `tasks.id`。对 `(project, source_type, source_id)` 加唯一约束，防止同一执行绑定多个调用号。执行状态和用量仍从原表读取。

登记表用 `is_explicit` 记录调用号来源。首次受理时，只有下游通过 `Idempotency-Key` 显式传入合规调用号才记为 `true`。在[快捷入口选取备用键](../../maas_platform/api.py)前判断，重试不改变首次登记的来源。备用键也可能是 UUID，不能仅凭格式判断能否在列表中返回。

1. **校验调用号。** 启用强制传号后，所有同步、异步入口都要求显式传入一个 `Idempotency-Key`，缺失、重复或不符合小写标准 UUIDv4 格式时返回 422。[OCR 快捷入口](../api/CONSUMER-OCR.md#当前异步接口)也不能回退到诊断 ID、正文或随机键。兼容期的旧键处理见[切换顺序](#切换顺序)。
2. **同一事务登记。** 每次提交都重新鉴权。排队、容量检查和[远程输入下载](../../maas_platform/task_image_url.py)前先查登记，最终在[同步准入](../../maas_platform/sync_ingress.py)或[异步受理](../../maas_platform/service.py)的准入锁内复查。首次受理时，登记行与同步活动或异步任务在同一事务提交，提交后才能派发。仅等待容量、受理前拒绝或事务回滚均不占号。并发插入由主键裁决，冲突方重读已提交记录并按下表处理。
3. **核对请求内容。** 同步活动保存协议、摘要版本和请求摘要，覆盖操作、规范模型、原请求参数、输入及流式选项，排除凭据和诊断 ID。只保存摘要，不保存提示词或图片。异步沿用[任务请求摘要和兼容规则](../../maas_platform/task_submission.py)。默认值或模型版本变化不能触发原调用重新执行。

| 同项目内再次提交已登记的调用号 | 处理 |
|---|---|
| `sync` 与 `async` 交叉复用，或同一方式下请求内容不同 | 返回 `409 IDEMPOTENCY_CONFLICT`。不创建第二次执行，不覆盖原关联 |
| 同步同号同内容 | 返回 `409 REQUEST_ALREADY_REGISTERED` 和按调用号查询的路径。进行中、已结束和结果未知都不再派发。同步结果重放由 [E4](ENHANCEMENTS.md#e4同步接口持久幂等与原结果复用) 跟踪 |
| 异步同号同内容 | 沿用[任务提交契约](../api/README.md#异步任务提交)，首次创建返回 202，重复提交返回 200 和原任务。等价的标准任务与 OCR 快捷请求复用同一任务 |

**终态与收据一起提交。** 复用[同步](../../maas_platform/sync_ingress.py)、[异步](../../maas_platform/service.py)完成事务和[来源唯一约束](../../maas_platform/migrations/006_ocr_usage_records.sql)。符合计量条件却缺收据时回滚，不得报告 `no_usage`。非流式提交后再回成功，[Chat](../../maas_platform/chat_stream.py) 和 [Responses](../../maas_platform/responses_stream.py) 提交后再发终态。进程崩溃或提交结果不明时先查持久状态，无法确认则保留未知，禁止超时自动重派。异步仍允许任务内部的合法尝试，GPUStack 也可能内部重试。

**保持可追溯。** 登记记录与执行来源一起保留，失败、取消和未知的调用号同样不得因结果过期而复用。首版不自动清理这些关联。后续归档须保留可查询的去重依据。已入账事实禁止原地改量或删除。争议按收据 ID 核查，商业调账由下游另记，缺少真实证据不得追补。

**超时与成功竞争。** 当前[超时逻辑](../../maas_platform/service.py)可能留下 `state=COMPLETED`、`outcome=UNKNOWN`，而同步完成逻辑仍允许更新 `UNKNOWN`。实施时须按业务结果和收据共同判定。两条路径持同一把锁，只有仍允许完成的执行可以写成功。超时已提交未知时，迟到结果和重启不得改写收据。条件更新未命中要复查，缺少已提交的成功证据时不得发出成功末包。异步任务也需优先识别未确认的执行记录，不能将其当作已确认失败。

## 5. 连续对账

**统一使用 `GET /maas/v1/usages`。** 省略 `after_seq` 时按时间检索，显式传入时按入账序号对账，包括 `after_seq=0`。两种模式都从凭据确定项目，只读同一张最终收据表，返回 `Cache-Control: no-store`。

| 约定 | 普通查询 | 增量对账 |
|---|---|---|
| 允许的参数 | `start_time`、`end_time`、`model`、`source_type`、`cursor`、`limit` | 必传 `after_seq`，可选 `through_seq`、`limit` |
| 范围和顺序 | 沿用带时区的 `[start_time, end_time)`，按 `(created_at, id)` 升序，包含匹配的历史未编号收据 | 当前项目全部已编号收据，按 `usage_seq` 升序读取 `(after_seq, through_seq]` |
| 响应字段 | `items`、`has_more`、`next_cursor`。末页游标为 `null` | `items`、`has_more`、`next_after_seq`、`through_seq`。末页仍返回进度 |

两种模式的 `limit` 均默认 100，范围 1–500。普通查询可按 `source_type=sync` 或 `source_type=async` 筛选，翻页须保持原筛选条件，历史拼写见[切换顺序](#切换顺序)。例如 `GET /maas/v1/usages?model=Qwen3.5-9B-FP8-POA&source_type=sync&limit=100`。

**增量进度覆盖整个项目。** 假设第 41、43 笔属于模型 A，第 42 笔属于模型 B。若只读取模型 A 并把进度推进到 43，下一轮就会跳过第 42 笔。因此下游先完整导入，再按模型或调用方式汇总。混用两组参数（例如 `?after_seq=41&model=ocr.default`）、传入 `through_seq` 却省略 `after_seq` 或重复传参均返回 `422 INPUT_INVALID`，不得静默忽略筛选条件。

### 为什么要有入账序号

列表的 `created_at` 使用 PostgreSQL [事务开始时间](https://www.postgresql.org/docs/current/functions-datetime.html#FUNCTIONS-DATETIME-CURRENT)，收据中的 `recorded_at` 是构造时间，两者都不保证提交顺序。直接换成[普通自增序列](https://www.postgresql.org/docs/current/functions-sequence.html)也有同样问题，先取号的事务可以后提交。

在原收据表增加可空的 `usage_seq bigint` 和唯一索引 `(project, usage_seq)`。增加计数表 `usage_counters(project text PRIMARY KEY, last_seq bigint NOT NULL DEFAULT 0)`，每个项目一行，初始值为 0。完成校验和文件写入后，在原成功事务末尾执行 `UPDATE usage_counters SET last_seq = last_seq + 1 WHERE project = $1 RETURNING last_seq` 取得下一个序号，再写收据并提交。写入者统一先取现有业务锁再更新计数器。按 PostgreSQL [行锁规则](https://www.postgresql.org/docs/current/explicit-locking.html#LOCKING-ROWS)，后一个写入者要等前一个事务结束才能更新同一行。若前一个回滚，计数器也回滚。因此不会先读到 43、稍后才出现 42。持锁期间禁止网络调用和大文件写入，验收时测量锁等待和提交延迟。

### 列表项与增量进度

两个模式都直接在 `items[]` 返回收据字段，按 `items[].id` 去重。列表读取时平铺两个对账字段，保留原收据 JSON、单笔查询和结果文件的结构。

- `usage_seq` 是十进制字符串。历史未编号行在普通查询中为 `null`，不参与增量读取。
- **同步和异步都返回 `items[].client_request_id`。** 普通查询和增量对账按 `(project, source_type, source_id)` 左连接 `usage_requests`，关联前将历史 `task` 归为 `async`。`is_explicit=true` 时返回下游首次提交的调用号。异步的 `source_id` 仍为任务 ID。
- 无登记或 `is_explicit=false` 时保留收据，`client_request_id` 为 `null`。这包括无键调用、备用键和来源不明的历史键。不得用任务 ID、诊断 ID 或 `tasks.idempotency_key` 补值。启用强制传号后受理的新调用若缺号，须告警并挂起该笔计价。

首次增量对账使用 `GET /maas/v1/usages?after_seq=0`。此后从已持久化的最后序号继续。每轮首页省略 `through_seq`，服务端用一条查询或只读可重复读事务，从同一数据库快照取得已提交上界和首批收据。后续页携带该上界，期间新增的收据留给下一轮。

序号按整数比较，取值为非负 `bigint`。空值、非十进制整数、负数、溢出或 `after_seq > through_seq` 返回 `422 INPUT_INVALID`。若进度或指定上界超过数据库已提交上界，或应读区间出现缺号，停止读取并告警，不能返回成功空页或跳号推进。

**示例。** 下游已保存进度 41。请求 `GET /maas/v1/usages?after_seq=41&limit=1`，本轮上界为 43。第一页返回第 42 笔同步调用的收据。

```json
{
  "through_seq": "43",
  "next_after_seq": "42",
  "has_more": true,
  "items": [{
    "usage_seq": "42",
    "client_request_id": "8c1576e5-95bc-4a90-a18a-73c8b36650fb",
    "id": "usage_sync_example",
    "source_type": "sync",
    "source_id": "example",
    "status": "final",
    "model": "Qwen3.5-9B-FP8-POA",
    "revision": "example-revision",
    "recorded_at": "2026-12-18T03:00:00Z",
    "tokens": {
      "status": "available",
      "input_tokens": 45,
      "output_tokens": 1,
      "source": "upstream_reported",
      "reason": null
    }
  }]
}
```

保存第 42 笔后，请求 `GET /maas/v1/usages?after_seq=42&through_seq=43&limit=1`。第二页返回第 43 笔异步任务的收据，`client_request_id` 与创建任务时传入的调用号一致。

```json
{
  "through_seq": "43",
  "next_after_seq": "43",
  "has_more": false,
  "items": [{
    "usage_seq": "43",
    "client_request_id": "8c1576e5-95bc-4a90-a18a-73c8b36650fc",
    "id": "usage_async_task_example",
    "source_type": "async",
    "source_id": "task_example",
    "status": "final",
    "model": "ocr.default",
    "revision": "example-revision",
    "recorded_at": "2026-12-18T03:01:00Z",
    "successful_images": 1,
    "tokens": {
      "status": "unavailable",
      "input_tokens": null,
      "output_tokens": null,
      "source": null,
      "reason": "UPSTREAM_USAGE_ABSENT"
    }
  }]
}
```

即使第 44 笔已提交，本轮也只读到第 43 笔。下一轮请求 `GET /maas/v1/usages?after_seq=43` 才能取到第 44 笔。

`next_after_seq` 取本页最后一笔的 `usage_seq`，空页沿用 `after_seq`。`has_more` 等于 `next_after_seq < through_seq`。例如进度已到本轮上界时，返回 `{"items":[],"has_more":false,"next_after_seq":"43","through_seq":"43"}`。

### 下游如何只记一次

非流式响应、流式结束事件可用于即时展示。按调用号查到的 `usage` 和列表中的 `items[]` 共用同一导入逻辑。

1. 同步和异步都按 `client_request_id` 关联订单，按收据的 `id` 去重。单笔查询使用请求路径中的调用号，列表使用 `items[].client_request_id`。比对收据内容时排除列表附加的 `usage_seq` 和 `client_request_id`，单独核验序号和调用关联。内容冲突、调用号不一致或同一调用出现第二张收据时挂起并告警。
2. 在下游同一数据库事务中保存本页收据、待核查项、`next_after_seq` 和未完成批次的 `through_seq`。写入失败不推进进度，重读时利用唯一约束去重。单笔查询和普通列表均不能推进增量进度。若并行导入，进度更新须校验原位置，避免覆盖进度。
3. 可关联且单位有效才交给下游计价。订单尚未关联、用量缺失和冲突都持久化为待核查项，不能丢弃或阻塞后续页面。扣费也要以收据 ID 防重，外部扣款结果不明时先查原扣款记录，确认支持幂等后才按原键重试。MaaS 无法替下游保证扣款事务成功。
4. `has_more=true` 时将 `next_after_seq` 作为下一页的 `after_seq`，保留原 `through_seq`。到达上界后保留进度，下一轮省略 `through_seq`。每批核对序号范围、唯一收据数和待核查数，按模型、版本分别核对输入、输出、页和张。账期按双方约定的时区和下游订单规则处理，迟到收据按原调用归属补核，不能只按自然日截止时间截断。
5. 从下游发起记录反查未匹配调用。无收据的调用不会出现在增量列表里，按调用号查询即可区分等待、明确无用量和未知。若已入账，直接导入返回的 `usage`。没有订单归属的收据严禁按临近时间分配给某个用户。

## 6. 切换、回退和验收

### 切换顺序

**历史调用号兼容。** 停止旧写入者后，按项目将 [`tasks.idempotency_key`](../../maas_platform/migrations/001_initial.sql) 中严格符合小写标准 UUIDv4 的键登记到 `usage_requests`，指向原任务。来源无法确认的历史键和兼容期备用键标记为 `is_explicit=false`，仍占号防重，列表不披露键值。只迁移关联，不补收据或入账序号。历史任务无收据且无法确认计量结果时返回 `unknown`，不能据此扣费。

兼容期保留原异步幂等规则，包括快捷入口的备用键。最终采用的键符合调用号格式时，必须走共享登记。其余旧键仍由任务表按原字符串去重，不转换为 UUID，不通过新查询接口暴露。无键同步调用沿用原行为，无法按号查账或防重。启用计费的凭据必须遵守[显式传号规则](#防止同一次调用被重复派发)。

**调用方式兼容。** [现行接口](../api/README.md#用量列表分页与对账)用 `task` 表示异步任务。切换前下游先兼容两种拼写。切换后新异步收据统一写 `async`，历史异步收据在查询时也统一返回 `async`。历史收据原文、已归档的结果文件和收据 ID 保持不变。数据库唯一约束和下游收据比对都要将两种拼写归为同一调用方式，防止重复入账或误报内容冲突。下游按 `source_type` 判断调用方式，不解析 ID 前缀。

**按任务 ID 查询用量的迁移。** 在 OpenAPI 和客户手册中将 `GET /maas/v1/tasks/{task_id}/usage` 标为废弃，示例改用[任务详情](#用量查询接口分工)。兼容期内保留旧路径及其错误语义。[任务详情与旧接口](../../maas_platform/service.py)目前都只匹配 `task`，切换时须同时匹配 `task` 和 `async`，避免漏查新收据。确认下游完成迁移后，再移除旧路由及其在边缘白名单和模板中的规则，同步更新 OpenAPI、手册和测试。

**用量列表兼容。** 在 [FastAPI](../../maas_platform/api.py)、[边缘白名单](../../deploy/maas/edge.nginx.conf)及其模板中为现有 `GET /maas/v1/usages` 放行 `after_seq` 和 `through_seq`。OpenAPI 和 SDK 示例在同一操作下说明两组互斥参数及其分页响应。下游先兼容列表项新增字段。普通查询游标绑定筛选条件，切换异步筛选值时从原时间窗口首页重查，按收据 ID 去重。

1. **先兼容。** 在同一业务库增加共享登记表、请求摘要、收据序号和项目计数器。同步与异步共用登记逻辑和收据写入函数。验证两种入口都能转发调用号，且不会透传给引擎。
2. **划定起点。** 切换时暂停新受理，排空旧队列和在途请求，停止旧写入者，核查未知调用。登记历史调用号，逐项核对项目、调用号与任务 ID，冲突未解决前不开放新受理。封存未决清单，未确认归属的旧请求不得混入自动扣费。冻结并导出已有收据 ID 清单与汇总，交叉核对后作为历史基线。历史行序号保持空值，仍可按收据 ID 或通过普通查询核验，不回填、不重新收费。所有新写入者就位后，用数据库约束拒绝新增无序号收据，计数从 1 开始，此时才开放增量对账。
3. **先对账，再启用扣费。** 新旧读取方式并行比对，验证调用号到达率、去重、缺量和未匹配项。下游按已核对的序号保存正式起点，启用强制带键后才开始自动计价。轮换密钥时新旧凭据须采用同一模式。探针由服务端身份识别，禁止调用方自行声明免计量。压测和清理脚本只使用隔离测试资源，不能沿用[验收后删除合成记录](../../results/qwen4-lan-20261216/README.md)的方式清理正式序号。
4. **回退。** 优先暂停增量消费并保留共享登记和去重约束，继续按收据 ID 和用量列表核验。旧程序无法执行统一登记或写入序号时，先停止相关接单，禁止静默退回无键派发。备份恢复前暂停计费和写入，比较恢复点、已发布序号与下游已保存的收据 ID。连续性无法证明时封存差异，核清丢失区间前不重新发号，禁止用新收据覆盖旧序号。

### 上线前必须验证

| 场景 | 可检查的结果 |
|---|---|
| 调用方式 | 流式与非流式同步调用均为 `sync`，异步任务均为 `async`。按 `source_type=async` 筛选能查到历史异步收据，原 ID 不变且无重复 |
| 单次查询 | 同步和异步都只传调用号。四种状态都返回正确的 `source_type`，只有异步返回 `task_id`。已入账时一次取得 `status=final` 和完整 `usage`，与按收据 ID 核验的结果、去掉两个列表附加字段后的收据逐字段一致。重复导入只记一次。其余三种状态返回 `usage: null`，无可见登记返回 404 |
| 列表兼容 | 经客户入口省略 `after_seq` 时可筛选并用 `next_cursor` 翻页，能查到历史未编号收据。传 `after_seq=0` 时从第 1 笔起读取全部已编号收据。两种模式对同一收据返回相同的 `items[]` 字段 |
| 列表调用号 | 覆盖流式、非流式、标准异步任务和 OCR 快捷入口。显式传号时，普通查询和增量对账均原样返回调用号。丢失异步受理响应后，仅凭列表调用号即可关联订单。按号查回的 `task_id` 与异步列表项的 `source_id` 相同 |
| 兼容键 | 使用符合 UUID 格式的备用键、来源不明的历史键或无键调用时，适用的列表仍返回收据，调用号为 `null`。同号重试不改变披露规则，不影响分页或去重 |
| 参数校验 | 从客户入口和应用分别验证。增量参数混用时间、模型、调用方式或 `cursor`，缺少 `after_seq` 却指定上界，序号为负、重复或区间反向，均返回 `422 INPUT_INVALID`。两种模式都验证 `limit` 的 1、500 和越界值 |
| 对账翻页 | 按[分页示例](#列表项与增量进度)从 41 拉到 43，翻页期间提交的 44 在下一轮可见。进度等于上界时空页保留进度。区间缺号时告警且不推进 |
| 项目内全局唯一 | 同项目不同凭据以同号分别提交同步和异步请求，覆盖两种先后顺序和并发。只有一方受理，另一方返回 `409 IDEMPOTENCY_CONFLICT`。查号始终指向已受理的一方，最多一张收据。首次受理事务回滚后不残留登记 |
| 旧键与重试 | 历史 UUID 调用号仍指向原任务，同号同步请求冲突。标准任务和 OCR 快捷入口同号同内容重试返回 200 和原任务。用不符合调用号格式的旧键查询返回 422。结果过期、失败或取消均不释放调用号 |
| 任务查询迁移 | 兼容期内，对新旧异步任务核对任务详情的 `usage`、旧接口响应和按收据 ID 查询的结果，三者逐字段一致，结果文件过期后仍成立。可见任务无收据时验证两种响应差异，任务不存在或跨项目时两条任务路径均返回 `404 NOT_FOUND` |
| 同模型、同内容、同数量并发 | 100 个不同调用号全部成功应有 100 张不同收据。单个同步调用号并发重发 100 次，成功时只有一次 MaaS 派发和一张收据。同键改内容返回 409，不触发推理 |
| 断连与崩溃 | 覆盖响应头前、流式终态前、收据提交后末包前、数据库提交结果不明。只读查号与最终收据一致。未知先提交时迟到结果不入账，成功先提交时不被超时覆盖 |
| 精确数量 | 通过实际响应、已知输入和独立任务结果核对。覆盖 Chat 和 Responses 正常与截断，token 真实为零、缺失或非法，单张空白图、十页跨窗口文档、结果过期。每个样本的张、页、输入和输出逐项相符 |
| 异步与权限 | 丢失受理响应且模型已下架时，按调用号仍能查回任务 ID、计量状态和已提交的收据。重复提交、重试、重复下载不增收据。同项目轮换可继续核对，撤销凭据和跨项目查询不可见，探针无收据 |
| 增量与故障 | 重跑 [#105 并发案例](https://github.com/WTaoGitHub/cybercafe-maas/issues/105#issuecomment-7652113796)，再覆盖回滚、分页时新增、重复读整页、下游提交前后崩溃、进度超界和备份回退。独立预期集合与下游唯一收据集合一致，已登记的待核查项可追踪，重复扣费为零 |
| 性能和运维 | 同负载对比切换前后的吞吐、提交延迟、锁等待和存储增长。用 GPUStack 汇总排查流量差异，用独立调用清单验证收据，避免用同一张表的两种投影互证 |

本地 PostgreSQL 并发回归、隔离 GPUStack 实测、下游联调和发布结果分别记录。当前只完成设计，以上均为验收条件。
