# MaaS 模型详情与模型 ID 唯一性

2026-12-18 · [E14 多模型 API](ENHANCEMENTS.md#e14-multimodel-api) · [Issue #146](https://github.com/WTaoGitHub/cybercafe-maas/issues/146) · **模型详情首版已通过测试环境实机验收**。[客户手册](../api/README.md#模型详情) · [发布步骤](../../deploy/maas/MODEL-ONBOARDING.md#publish-models) · [隔离验证](#verification) · [实机验收](#live-acceptance)

**一个可调用名称只能归属一个 MaaS 逻辑模型。每个逻辑模型只有一个对外 ID。** 客户从列表选 ID，按 ID 获取模型的调用方式、参数名称和主要限制，再把详情返回的 `id` 填入推理请求的 `model`。已使用内部 ID 的客户端可继续提交该 ID。

**调用能力在发布时生成并长期保存，可见性与授权每次查询都检查。** 同一服务显式替换部署后可沿用原 ID，新增独立服务时分配新 ID。MaaS 新增兼容参数或调整平台限制时，为原 ID 重新生成快照。模型下线或权限撤销后，即使快照还在，客户也无法再通过详情取得它。

| 操作 | 回答的问题 | 约定 |
|---|---|---|
| `GET /maas/v1/models` | 当前凭据能看到哪些模型？ | 保持 [#90](https://github.com/WTaoGitHub/cybercafe-maas/issues/90) 的四字段列表、排序和空列表行为 |
| `GET /maas/v1/models/{model_id}` | 已知这个名称，怎样发起一次有效调用？ | 单个模型对象，支持 OpenAI SDK `models.retrieve()`，附精简扩展字段 |
| [OpenAPI](../api/OPENAPI.md) 与模型指南 | 怎样构造消息、处理嵌套参数和解析事件？ | 继续由各协议文档说明，详情不内嵌 Schema 和示例 |

[完整 Qwen4 响应](examples/model-detail/qwen4.json) · [完整 PP-OCRv4 响应](examples/model-detail/pp-ocrv4.json) · [快照与更新规则](#snapshot) · [名称校验](#names) · [迁移和验收](#rollout)

## 1. 请求与可见性

```http
GET /maas/v1/models/Qwen4-35B-A3B-Lite-EDL HTTP/1.1
Authorization: Bearer <MAAS_API_KEY>
Accept: application/json
```

- 接受一个区分大小写的对外 ID 或兼容的内部 ID。例中的对外 ID 与 `qwen4-35b-a3b-ud-q4-k-xl` 在相同目录、权限和上游状态下返回相同内容。只按名称精确查找，不做模糊匹配、自动转小写或按 GPUStack 数字 ID 查找。
- GET 无请求体，无查询参数。详情无副作用，不发起推理、不占执行并发、不产生任务或用量。模型可见不保证有空位，实际推理仍可能返回 429。客户端可在选模型时查一次，无需在每次推理前查询。
- 复用列表的 Bearer 凭据与[项目隔离规则](SERVICE-ACCESS-POLICY.md)。可见需要同时满足 **在当前目录登记、允许展示、当前凭据绑定了该逻辑模型、上游目录存在对应路由、目标授权通过**。不因知道别名而绕过其中任何一项。隐藏测试模型仍按既有策略接受已授权的显式推理，列表和详情均不展示。
- 仅描述当前 MaaS 入口。外部网关可能有独立计价名、请求大小和格式限制，见 [#141](https://github.com/WTaoGitHub/cybercafe-maas/issues/141)、[#144](https://github.com/WTaoGitHub/cybercafe-maas/issues/144)、[#145](https://github.com/WTaoGitHub/cybercafe-maas/issues/145)。不改动下游网关。
- [边缘白名单](../../deploy/maas/edge.nginx.conf)只放行一个合法模型路径段。拒绝额外层级、空段、点路径、编码分隔符和重复解码，实际验证原始 URI 与规范化路径。保留 [#104](https://github.com/WTaoGitHub/cybercafe-maas/issues/104) 已退役的 `/maas/v1/models/{name}/capabilities` 为 404。客户入口不暴露 GPUStack 原生路径。

接口上线后，客户端可用 Python SDK 查询名称并选择入口。示例的最后一行会实际发起推理。

```python
import os
from openai import OpenAI

base = os.environ["MAAS_BASE_URL"].rstrip("/")
client = OpenAI(base_url=f"{base}/maas/v1", api_key=os.environ["MAAS_API_KEY"], max_retries=0)
detail = client.models.retrieve("Qwen4-35B-A3B-Lite-EDL")
model_id = detail.id
endpoints = detail.model_extra["endpoints"]
if "/maas/v1/responses" in endpoints:
    response = client.responses.create(model=model_id, input="请用一句话介绍自己。")
```

### 状态码与错误

应用返回 JSON，成功和失败均带 `X-Request-ID`、`Cache-Control: no-store`。错误沿用 [MaaS 错误封装](../../maas_platform/api.py)。不可见目标的响应如下。

```json
{"error":{"code":"MODEL_NOT_FOUND","message":"Model not found","retryable":false,"request_id":"req_example"}}
```

| HTTP | 错误码 | 返回条件 |
|---|---|---|
| 200 | — | 直接返回单个模型，不能加 `data` 外层 |
| 401 | `UNAUTHENTICATED` | Bearer 缺失、无效或本地未登记 |
| 403 | `AUTH_DENIED`、`AUTH_REVOKED` | 上游在凭据认证阶段拒绝，或凭据绑定已撤销 |
| 404 | `MODEL_NOT_FOUND` | 未知、隐藏、退役、未授权、上游未列出或目标鉴权拒绝。统一正文，不回显名称、内部路由和拒绝原因 |
| 422 | `INPUT_INVALID` | 到达应用的非法名称或不支持的查询参数。边缘可更早拒绝非法路径（404）或查询参数（400），此时不保证应用 JSON |
| 503 | `AUTH_UNAVAILABLE`、`MODELS_UNAVAILABLE` | 上游超时、不可达、目录结构损坏或路由 ID 不唯一，允许退避重试 |
| 503 | `BINDING_INVALID`、`MODEL_CATALOG_INVALID` | 本地绑定或目录无效，或已授权目标的能力快照缺失、损坏、版本不匹配。需修复发布内容，禁止回退到旧授权或旧快照 |

除上表可重试的上游故障外，`retryable=false`。凭据认证先于模型存在性判断。上游成功返回空列表与请求上游失败要分开处理。

## 2. 成功响应

保留 [ListedModel](../../maas_platform/schemas.py) 的顶层四字段。以此为基类声明详情响应的扩展字段，并在序列化时省略不适用的可选字段。列表仍只返回四字段。下表前两行取自本次查询的列表项，其余行取自当前发布版本的能力快照。`created` 只表示路由创建时间，不能用来判断快照是否更新。

| 字段 | 类型与含义 |
|---|---|
| `id` | 字符串，标准对外 ID。用内部 ID 查询也返回对外 ID。历史 OCR 任务和收据仍可使用原逻辑名 |
| `object`、`created`、`owned_by` | 固定字符串 `model`、GPUStack 路由创建时间（Unix 整数秒）、上游提供的归属字符串。与同一状态下的列表项逐值相同 |
| `input`、`output_formats` | 非空字符串数组，表示可用输入种类和输出格式。格式名描述客户收到的数据，`ocr_json` 表示含文字与行信息的 OCR 对象 |
| `limits` | 当前模型适用的正整数上限、默认值和媒体类型。未知值省略，缺失不表示零或无限制 |
| `endpoints` | 以完整 MaaS 路径为键的非空对象。每项均为 POST，未列出的推理入口不支持 |
| `task_result` | 仅异步模型提供。用提交返回的 `id` 替换 `path` 的 `{ident}`，GET 查询，`status=SUCCEEDED` 时按 `result_pointer` 读取，未内联时沿用已有文件下载流程 |

**每个入口的参数**。下列字段仅对其所在入口生效。路径如 `text.format` 表示嵌套 JSON 属性，客户端应构造 `{"text":{"format":{"type":"json_object"}}}`，不能把点号原样作为字段名。

| 字段 | 规则 |
|---|---|
| `mode`、`streaming` | `sync` 或 `async`、是否可传 `stream=true`。支持流式时默认仍为非流式 |
| `streaming_timeouts` | 可选，仅在 `stream=true` 时生效。`first_output_seconds` 从开始调用 GPUStack 到首次正文，`idle_seconds` 从最近一段非空正文到下一段正文或终态。心跳与空事件不重置计时 |
| `required`、`optional` | 必填字段和可调选项的名称数组。固定为关闭的选项、兼容旧拼写和完整类型约束留在协议文档。可选列表缺失等同空数组 |
| `exactly_one_of`、`at_most_one_of` | 前者必须恰好一个有效值，后者至多一个。与必填条件同时成立。两个输出上限都不传时使用默认值 |
| `image_source`、`image_roles` | `data_url` 表示内嵌图片。角色数组限制哪些消息可放图。异步任务直接按互斥输入字段选择来源 |
| `idempotency_key_required` | 异步入口是否强制提供 `Idempotency-Key`。可选时仍建议首次提交前生成并在同一请求重试时复用 |
| `fixed_task_timeout_seconds`、`default_task_timeout_seconds` | 异步任务固定期限或可覆盖的默认期限，二者互斥。自受理起包含排队、执行、重试和结果保存 |
| `json_string_at` | 成功响应内需要二次 JSON 解析的字符串位置。它和 `result_pointer` 均采用 JSON Pointer，例如 `/choices/0/message/content`。先检查字段存在及类型，不能将缺失当作空结果 |

**限制的计算口径**。字节均为 B，时间均为秒，图像像素按宽 × 高计算。

- `max_request_bytes` 是含 Base64 开销的完整 JSON 请求体上限，取应用与受控入口已知上限的较小值。`image_types`、`max_images`、`max_total_image_bytes`、`max_pixels_per_image` 分别约束静态图片类型、单次张数、解码后文件合计字节及单张像素。上传文件与 URL 来源另受各自入口约束。
- `context_window_tokens` 表示输入与输出合计可用的上下文长度。token 是模型处理文字或图片时使用的计数单位。`max_output_tokens` 限制可申请的输出长度，`default_output_tokens` 是省略时的有效值。Qwen4 Q4_K_XL 的详情省略固定上限 `limits.max_output_tokens`，保留各入口的输出参数。Basalt-Ada 预留 8 个位置，申请 8,192 时，输入和模板最多占 49,152 − 8 − 8,192 = 40,952。长输入、超时和提前结束都可能缩短实际输出。
- `execution_timeout_seconds` 是同步推理时限或异步单次执行预算。配置了 `streaming` 的同步生成模型取 `max_runtime_s`，旧目录仍取 `min(max_runtime_s, 120)`。流式输出不延长总时限。异步还受任务剩余期限约束。若同模型两种模式的预算将来不一致，公共层省略该字段，分别写入入口，禁止将一个入口的值套给另一个。

**兼容与体积**。不提供 `alias` / `aliases`、额外展示名、完整 Schema、请求示例、实时容量、价格或内部部署信息。扩展字段允许向后兼容地增加，客户端应忽略未知字段。Python SDK 可读 `model_extra`，Node.js 在运行时保留扩展，TypeScript 需自定义扩展类型。两份示例按紧凑 UTF-8 序列化均为 1,138 字节，较移除三个标准字段的版本各增加 60 字节。文件为便于阅读保留缩进。此大小用于回归对照，不截断合法响应。

<a id="snapshot"></a>
## 3. 发布时生成能力快照，查询时检查可见性

### 3.1 哪些变化需要新 ID

[Qwen4 P6 上线实例](../../results/qwen4-video-20261214/ADA-4080S-P6-LIVE.md#maas-原位替换验收)沿用服务身份，验收了从 33,792 到 49,152 的替换。

能力快照记录某一版 MaaS 对每个逻辑模型提供的调用方式、参数和限制。模型的部署参数可以长期固定，MaaS 接受的参数仍会演进。例如 Qwen4 在原 ID 下先后支持了 [Responses 的 JSON 对象输出](https://github.com/WTaoGitHub/cybercafe-maas/issues/136)和 [Chat 的 `seed`](https://github.com/WTaoGitHub/cybercafe-maas/issues/139)。客户在单次请求中调整 `seed` 或 `temperature` 不影响模型 ID 和快照。

| 发生的变化 | ID 与快照处理 | 客户看到的结果 |
|---|---|---|
| 原位替换现有服务的权重、量化、引擎或上下文 | 用 `--replace K` 明确选择，保持目录键、名称归属、驱动和客户授权，登记新 `revision`，重新验收和生成快照 | 客户继续使用原 ID 和密钥。允许扩大上下文，禁止缩短或丢失已核实的上下文 |
| 新增独立服务 | 用 `--add K` 分配独立目录键和标准 ID，单独验收、授权并核对容量 | 原入口继续提供原服务，新入口独立可见 |
| 仅[变更对外 ID](../../deploy/maas/MODEL-ONBOARDING.md#external-model-id) | 保留 K、`revision` 和部署验收记录，更新名称记录并重新生成快照 | 对外 ID 和内部 ID 都能提交，响应统一返回当前对外 ID |
| MaaS 增加兼容入口或参数，调整请求体上限、默认值或执行时限 | 保留 ID，按候选代码和生效配置重新生成快照，随该版本一起切换。收紧限制仍需评估兼容性 | 新规则与实际请求校验同时生效，客户端再次查询即可取得 |
| 扩缩容、换卡、迁移节点、暂时下线，或重建参数相同的路由 | 部署能力不变时保留 ID 和能力数据。路由变更须核对新目标与原验收结果一致 | 上游未列出时返回 404，重新列出且授权通过后恢复 200。路由重建后 `created` 可能变化 |
| 为已发布的模型授予或撤销访问权限 | 更新绑定或上游授权，无需重建快照 | 每次按当前权限和目录决定是否返回，没有跨请求的授权缓存 |

### 3.2 生成、保存与核对

1. **部署验收取得固定参数。** 按[模型接入流程](../../deploy/maas/MODEL-ONBOARDING.md)核对 [GPUStack 部署清单](../../deploy/gpustack-models/README.md)和实际目标。需要确认生成模型上下文时，由验收工具使用受控推理凭据调用 `GET /v1/models?with_meta=true`，按完整路由名匹配，按下表提取已核实的值。只在验收记录中保留必要结果和来源，无需保存原始 `meta`、凭据或整份上游响应。
2. **区分部署变化与平台变化。** 在发布记录中按 `K` 保留已验收的模型身份和固定参数摘要，覆盖权重标识、量化规格、影响调用的引擎参数及已确认的上下文长度。排除副本数、机器位置、路由时间和平台限制。与同一归属的历史记录比较，包括退役后恢复。普通升级和退役后恢复不得修改已确认参数。显式原位替换按新版本记录，旧版本的部署验收和快照留在原发布目录。同一路由的所有引用必须一致。若只有可选字段从未知变为已核实，确认部署未变后可在原 ID 下补录。
3. **发布工具自动生成。** 在候选 MaaS 版本中，使用实际生效的目录、入口限制、[适配器](../../maas_platform/adapters.py)和请求校验规则，合并验收结果，为每个可展示目录项生成一份扩展字段。首次接入、MaaS 版本或相关配置变更时执行。部署未变可复用已有验收结果，纯平台发布无需重新连接 GPUStack。两份响应示例只用于文档和回归。
4. **随发布版本长期保存。** 发布工具生成只读的 `model-capabilities.json`，按 `K` 索引。文件记录格式版本、目录摘要、平台版本及影响能力的有效配置摘要，每项关联标准 ID、部署摘要和扩展字段。将文件摘要纳入[同一发布清单](#publication)。只允许 `input`、`output_formats`、`limits`、`endpoints`、`task_result` 进入响应扩展。别名共用一项。标准 ID 仅用于核对归属。快照不保存授权、就绪状态或上游列表项。
5. **API 加载时校验。** 按同一发布版本校验文件摘要、格式、目录、名称归属、平台代码和生效配置，确认可展示项完整且无重复，再一次性加载到内存。候选校验失败则拒绝切换。快照随版本保留，进程重启直接加载，无定时刷新或按时间过期。运行中若发现已授权目标缺失或版本不一致，详情返回 `503 MODEL_CATALOG_INVALID`，不临时拼装、跨版本回退或从列表中删项。

**离线和异常处理。** 已验收且部署未变的模型即使暂时零副本，也可沿用验收结果生成本版快照，例如离线的 PP-OCRv4。存量模型首次迁移可使用能核对到同一部署的历史验收记录。新部署没有验收依据时只能预留名称，待就绪并通过验收后才允许公开。上下文长度为可选字段，首次缺失时按下表处理。已有验收值时，若无法确认仍是原部署，暂停该项变更。

**适用边界。** 这套方案依赖受控发布。同一路由被多个逻辑模型共用时，变更前须核对所有引用，确保各入口的验收记录与实际部署一致。若绕过发布流程直接修改 GPUStack 参数，普通目录查询无法实时发现变化。发现不一致时，暂停受影响模型的对外服务，核对部署并恢复原参数，或为新参数分配新 ID 后重新验收。禁止在客户查询中自行改写快照。

### 3.3 数据来源和缺失值

2026-12-17 在 GPUStack 2.2.3 用同一凭据对照，普通列表和带元数据列表各返回 3 款 Qwen，四个标准字段相同。MaaS 过滤隐藏测试款后返回 2 款。三款 OCR 当时均为零副本，管理面留存值不能充当在线能力。PP 示例的 `created` 沿用公开规范的示例值，恢复就绪后按真实列表取值。

| 信息 | 唯一来源与生成规则 |
|---|---|
| 身份、别名和授权 | 查询时使用[名称映射](../../maas_platform/model_ids.py)、有效目录、凭据绑定、GPUStack 目录及鉴权。服务端不输出上游路由或别名清单 |
| 上下文长度 | 部署验收时仅对语义已确认的生成模型读取 `meta.n_ctx` 或 `meta.max_model_len`。前者在 Qwen4 P6 和 NVFP4 G48-S3 均实测 49152，后者在 Qwen3.5 实测 2048。仅接受正整数，排除布尔值。两者都有时须同值。首次取值缺失、无效、字段冲突或证据不足时，省略该可选字段并记录原因。不得从输出上限、宣传值或旧副本信息猜测。与已验收值明确不符时阻止原 ID 发布 |
| 入口与流式能力 | 从 [SyncIngress](../../maas_platform/sync_ingress.py) 现有的逻辑名、驱动及协议条件提取共同判断，异步入口复用适配器与 `/ocr` 专属条件。不能按 GPUStack 的 `llm` 分类推断 |
| 入参和格式 | 由 [Chat](../../maas_platform/chat_connector.py)、[Responses](../../maas_platform/responses_connector.py)、[OCR](../../maas_platform/ocr_connector.py)、[快捷 OCR](../../maas_platform/consumer_ocr.py)、[任务](../../maas_platform/schemas.py) 的请求类读取类型、必填项和默认值。把现有校验函数中的模型条件、互斥组、有效默认值抽成可共享常量或纯函数，供校验、详情和 [OpenAPI 导出](../../scripts/api/export_openapi.py)共同使用 |
| 资源及时间限制 | [部署配置](../../maas_platform/config.py)、[请求体中间件](../../maas_platform/limits.py)、图片校验、[任务受理逻辑](../../maas_platform/service.py)及每个目录项的 `max_runtime_s`。按来源和协议计算实际限制 |
| 结果读取 | 每种协议维护一次结果提取方式。复用任务查询路径与结果结构，成功任务才解析结果。仅同步 OCR 声明二次解析位置 |

**避免重复维护**。按协议复用定义，模型只选择已支持的协议和必要差异。Pydantic 能提供字段声明，但无法自动输出业务判断。例如 Responses 接受正整数，9B 另限 2048，Q4_K_XL 由引擎检查剩余上下文。PDF 类型允许 72–300，实际仅接受 150 或 200。两处都取最终生效规则。不得运行时读取静态 OpenAPI、解析中文说明、扫描源代码或为每款模型维护独立的响应 JSON。两份示例仅用于文档与回归。

### 3.4 每次查询的处理步骤

复用[列表处理](../../maas_platform/api.py)和[鉴权连接器](../../maas_platform/auth.py)。同一请求固定使用同版目录、名称索引和能力快照。列表与详情共享可见性规则，详情只对目标模型鉴权。

1. 通过 `bearer_key` 和 `authenticate_with_model_response` 读取当前绑定，使用调用者凭据请求一次普通的 `GET /v1/models`，同时取得身份和目录。严格校验列表及四字段，按完整路由名匹配，包括组织前缀。重复 ID 报错，即使上游附带 `meta` 也忽略它。
2. 从精确名称索引解析 `K`，依次核对目录、展示策略、凭据绑定及 `upstream_model` 对应的路由。未命中统一返回 404。不得用客户输入拼接上游 URL 或直接选择路由。
3. 对命中项调用 `authorize(who, catalog_name, model)` 复查绑定，以目标路由名请求一次 `GET /token-auth`。模型级拒绝转换为 404，凭据错误和网络故障按第 1 节返回。上游失败时不能依靠本地快照返回成功。
4. 授权通过后，按列表规则将上游路由名替换为标准对外 ID，保留本次的 `object`、`created`、`owned_by`。按 `K` 取内存中的扩展字段，合并成单个详情对象。发布记录、摘要和验收时间均不对外返回。

成功请求仍有两次上游 GET。收益是能力字段稳定、可追溯，查询不再依赖实时元数据。服务端仅复用已发布的能力，不缓存授权、就绪状态或完整响应，继续返回 `Cache-Control: no-store`。遵循 [E8 清单](ENHANCEMENTS.md#e8-231-interaction-boundary)，客户请求不用管理凭据或管理接口，所有阶段均不直连引擎或 worker。无需新增数据库、轮询进程或 GPU。升级 GPUStack 时分别复验普通目录、验收元数据和目标鉴权。

### 3.5 首批五款公开模型

下表定义目录可见时的输出。模型的输入形式或输出格式若因入口而异，按入口声明差异，不能把某一入口的特性扩大到所有入口。未使用的图片、PDF、生成参数和异步结果字段均省略。

| 模型 | 入口及关键差异 | 主要限制与结果 |
|---|---|---|
| [Qwen4 Q4_K_XL](../api/MULTIMODAL.md) | 同步 Chat 和 Responses，均可流式。Chat 只允许 `user` 图片，Responses 允许 `user` 和 `assistant` 图片。两者支持 `seed`、文本、JSON 对象和指定结构的 JSON | [完整示例](examples/model-detail/qwen4.json)。最多 60 张内嵌图片，合计 10 MiB，单张 600 万像素。输出默认 512，由引擎校验申请值，执行上限 300 秒，流式首段与停顿各限 120 秒 |
| [Qwen3.5-9B](../api/TEXT.md) | 同步 Chat 和 Responses，均可流式。仅文本。沿用 Qwen4 的基础字段，移除图片、`seed`、`response_format` 与 `text.format` 等可调项。只有 Chat 增加 `min_tokens` | 输出默认 512，最大 2048，执行上限 60 秒，流式首段与停顿各限 30 秒。Chat 的两种输出上限仍互斥 |
| [PP-OCRv4](../api/CONSUMER-OCR.md) | 非流式 Chat 传内嵌图。异步 `/ocr` 使用顶层两选一，`/tasks` 使用 `input.image` 三选一。后者强制幂等键 | [完整示例](examples/model-detail/pp-ocrv4.json)。单图 10 MiB、2000 万像素，执行上限 25 秒。两种任务期限分别固定 120 秒、默认 120 秒。Chat 解析字符串，异步查 `/result` |
| [OvisOCR3](../api/EXTRACTION.md) | 仅 `/tasks`。同 PP 的图片三选一和必填头，可选 `input.prompt`、`parameters.max_tokens`、`parameters.temperature`、`parameters.response_format` 及公共任务选项 | 单张图。输出格式为 `text`、`json_object`、`json_schema`，输出默认 4096，最大 8192。执行上限 60 秒，任务默认 120 秒。`result_pointer` 为 `/result/text`，即便选择 JSON 仍是字符串 |
| [Unlimited-OCR-2](../api/DOCUMENT.md) | 仅 `/tasks`。必填头同 PP。`input.document` 下的 `artifact_id`、`document_base64`、`document_url` 三选一。可选 `parameters.dpi` 及公共任务选项 | 输入为 `image`、`pdf`，输出为 `document_json`，查 `/result` 取分页版面及 Markdown。执行上限 600 秒，任务默认 900 秒 |

标准任务的公共选项为 `timeout_seconds`、`max_attempts`。Ovis 增加 `limits.max_prompt_chars=8000`。文档模型单图限制同 PP，另设 `limits.pdf`，按[文件来源](../../maas_platform/documents.py)和[渲染校验](../../maas_platform/document_render.py)区分。

```json
{
  "max_bytes_by_source": {"artifact_id": 94371840, "document_base64": 10485760, "document_url": 94371840},
  "max_pages": 10,
  "dpi": [150, 200],
  "default_dpi": 150,
  "max_pixels_per_page": 10000000,
  "max_total_pixels": 21770000
}
```

上限来自当前部署基线，发布时须核对配置。若五款以外的新模型采用已有协议，复用该协议的字段与规则并增加接入样例。全新协议先定义并测试输入、限制和结果读取方式，再允许其进入公开目录。

<a id="names"></a>
## 4. 模型 ID 唯一性

### 4.1 归属和范围

**在同一 MaaS 服务的全部项目、凭据和集群之间，全局保留每个名称。** 目录键 `K` 是逻辑模型稳定的内部 ID，与当前对外 ID 一一对应。多个逻辑模型可以依照现有容量规则共用同一部署。GPUStack 路由、数字部署 ID、副本数、worker 和模型版本 `revision` 都不参与名称归属判断。

| 目录键 K | 标准对外 ID | 另外接受的公开输入名 |
|---|---|---|
| `ocr.default` | `PP-OCRv4` | `ocr.default` |
| `ocr.ovisocr3` | `OvisOCR3` | `ocr.ovisocr3` |
| `document.unlimited-ocr-2` | `Unlimited-OCR-2` | `document.unlimited-ocr-2` |
| `qwen3.5-9b-fp8` | `Qwen3.5-9B-FP8-POA` | `qwen3.5-9b-fp8` |
| `qwen4-35b-a3b-ud-q4-k-xl` | `Qwen4-35B-A3B-Lite-EDL` | `qwen4-35b-a3b-ud-q4-k-xl` |
| `qwen4-35b-a3b-nvfp4-5070` | `Qwen4-35B-A3B-Lite-EDL-NVFP4` | `qwen4-35b-a3b-nvfp4-5070` |

含隐藏测试款在内，现役目录的 7 个逻辑模型共有 13 个活动拼写。

按 [#141](https://github.com/WTaoGitHub/cybercafe-maas/issues/141) 切换后，原输入名 `Qwen4-35B-A3B-Lite` 仅保留历史占位，不再用于调用或筛选收据。第 5 节的首版验收记录沿用当时的名称和数量。

- **名字格式**。建议新名称采用 1–128 个 ASCII 字符，完整匹配 `[A-Za-z0-9][A-Za-z0-9._-]{0,127}`。推荐小写、连字符分隔，按需包含系列、版本、规模和量化规格。保留现有大小写。不得自动截断、去空格或拼接路由前缀。上游路由可单独存放完整名称，例如带组织前缀的路由无需用作客户 ID。
- **登记时忽略大小写检查冲突，调用时区分大小写**。`pp-ocrv4` 不可新增，查询它也不会自动命中 `PP-OCRv4`。同一归属下完全相同的 K 与标准 ID 只占一份名称。重复书写同一别名、别名形成链或环、仅大小写不同的第二个名称均拒绝。
- **保留和可调用分开**。K、标准 ID、公开兼容名、隐藏或本环境未启用的静态声明、已退役名全部占位。只有当前有效的标准 ID 和显式允许的公开输入名进入详情查找表。不能因为某个字符串是内部键、上游路由名或容量池名就自动对外开放。
- **升级与替换**。按[变更规则](#snapshot)保留服务名称归属。普通升级用 `--upgrade`，变更已验收的部署参数用 `--replace`。不能将旧名转给新键。按[模型接入流程](../../deploy/maas/MODEL-ONBOARDING.md)核对在途请求、权限、调用兼容性和回退条件。

### 4.2 一次校验，生成两种索引

在 [model_ids.py](../../maas_platform/model_ids.py) 及 [Settings.catalog()](../../maas_platform/config.py) 周围提供无网络副作用的公共校验函数。输入为候选完整目录、原始名称声明、保留记录和上一版归属。输出为按拼写精确解析的名称索引和按 K 取得标准 ID 的索引。校验过程中另建忽略大小写的占用表。

1. **解析时拒绝重复键**。用 `json.loads(..., object_pairs_hook=...)` 逐对象拒绝重复键，包括条目内的重复字段。合并多份目录前分别保留键来源，拒绝重复 K。静态映射以有序声明逐条读入并验证，完成后再生成现有的正向和反向字典。先做字典合并会丢失冲突证据。
2. **校验声明**。[对外 ID 配置](../../maas_platform/model_id_mappings.json)以已知 K 为键，每项只接受一个名称。未配置的模型沿用现有 ID 规则。为兼容已有发布记录，Qwen 保留 K 的 `key+id` 记录，复用 `alias` 角色登记对外 ID 的归属，配置不接受别名列表。本环境缺席的已知模型只保留名称。绑定和容量策略仍使用 K。
3. **登记所有名字**。对每条记录用小写 ASCII 名称查占用表。拼写相同且属于同一 K 的合法多角色合并，其他碰撞均输出两端来源和原因，阻止发布。对外 ID 必须能按精确拼写反查到原 K。
4. **比较版本**。新增、原归属升级、退役和恢复须有明确操作意图。新增命中任何已占名称即失败。升级必须基于原 K 和上一版摘要，不允许交换标准 ID、隐式抢占或在同一次更新中先删再复用。校验历史占位后才允许生成运行时索引。
5. **验证使用方**。列表、详情、推理和用量筛选共享同一归属关系。[三款 Qwen](../api/README.md#qwen-模型-id) 的响应和历史收据按当前映射展示。已存记录仍使用 K，幂等指纹、模型指纹和授权范围不变。

下列伪代码只展示冲突判断。登记前已校验角色、声明重复及历史状态。

```python
for spelling, owner, source in declarations:
    validate_ascii_name(spelling)
    folded = spelling.lower()
    previous = occupied.get(folded)
    if previous and (previous.spelling != spelling or previous.owner != owner):
        reject_conflict(previous.source, source)
    occupied.setdefault(folded, Claim(spelling, owner, source))

for owner in active_catalog:
    for spelling in public_inputs(owner):
        exact[spelling] = owner
    assert exact[public_id(owner)] == owner
```

例如新增 K 为 `PP-OCRv4` 的独立部署时，即使它指向另一条路由且只授予另一项目，也会与 `ocr.default` 的公开 ID 冲突。原实现的[同名遮蔽用例](../../tests/maas/test_integration.py)允许该目录并从列表中过滤一条。新设计在发布前拒绝整个候选目录，现役目录保持有效。

<a id="publication"></a>
### 4.3 退役、并发发布与成本

- **保留记录**。以现有受控发布清单为载体，增加随版本保存的名称归属记录，至少保留原始拼写、原 K、角色和状态。有效名称由配置推导，退役时自动结转被移除的 K、标准 ID 和兼容名。保留项只占名，不自动恢复可见性或授权。模型退役后仍可按原 K 查询历史用量。恢复须显式指向原模型并重新审核权限。若连原 K 都复用，单凭字符串无法区分升级与替换，因此发布审核必须核对模型身份和变更意图。
- **加载校验**。目录和名称记录随版本只读挂载，API 另挂载能力快照。名称记录携带目录与快照的预期摘要。各目录使用方核对目录摘要、版本和重新生成的占用表，API 再核对快照。缺失或不符就拒绝启用。运行角色无需读取运维发布清单或验收凭据。名称记录和快照独立于模型执行配置，避免改变既有任务的模型指纹。
- **并发发布**。将目录、名称归属、部署验收结果、平台版本、相关配置和能力快照的摘要纳入同一候选版本。取得发布锁后重验基线与候选摘要，再校验全量配置和历史记录。任一变化都要重新预检。全部通过后才原子切换版本指针，禁止单独覆盖快照。回滚保留已分配名称的归属并集及其部署验收历史。
- **成本**。当前由管理员发布静态目录。校验一次遍历全部名称，时间和内存均随名称数线性增加，不为单次详情查找新增数据库访问。仅做发布前检查会漏掉直接替换文件，故加载时也要检查。若未来出现多方并发在线注册，再评估事务式注册表和数据库唯一约束。首版不引入 UUID 或新注册服务。

<a id="rollout"></a>
## 5. 迁移、验收与回滚

### 5.1 实施顺序

1. **只读预检**。枚举全部实际目录、静态映射、绑定、容量配置和历史发布清单。输出冲突类别、名称、归属和文件位置，不输出密钥或私有路由。初建保留记录时核对历史任务、收据和已退役别名。若历史缺失，只能保证已核实范围和此后发布的唯一性，缺口由维护者核对后再签发基线。发现旧冲突先定归属、给新模型分配新名并通知受影响方，禁止静默重命名。
2. **先接入校验**。在目录生成、合并、发布检查、加载和服务启动时复用同一函数。核查 API、执行器、[准入](../../maas_platform/capacity_admission.py)、[观察器](../../maas_platform/capacity_observe.py)和[日报](../../maas_platform/gpu_daily_watch.py)等直接读目录的路径。启动发现冲突即失败。运行中读到损坏配置，依赖它的新请求停止受理，详情返回 503，执行器不得向歧义目标派发。不得借用旧授权继续服务。
3. **生成首版快照**。提取共享协议规则，核对存量模型的部署验收依据。按第 3 节离线生成并逐项核对扩展字段，将部署摘要和能力快照纳入发布预检。查询只读本次目录和已发布的快照。
4. **接入详情**。复用列表可见性规则，配置应用路由和精确边缘规则。同步 [OpenAPI 生成](../../scripts/api/export_openapi.py)、[校验脚本](../../scripts/api/validate_openapi.py)的 `{model_id}` 代换、操作总数和手册。采用 `operationId=getModel`，使用通用响应类型和两份示例。[现有公开范围测试](../../tests/maas/test_openapi_examples.py)继续生效，静态规范不重新枚举被移除的模型和参数。仅在目标授权通过后返回详情。
5. **受控切换**。先验证候选版本，暂停受影响的接入并按既有流程排空涉及模型指纹变更的任务。同批切换镜像、配置、名称记录和能力快照，按[单文件挂载约定](../../deploy/maas/control-plane/stacks/maas-core/README.md)重建受影响角色并核对一致性。应用就绪后开放边缘路由。单纯增加详情不需要重建推理副本。

### 5.2 验收清单

| 层次 | 必测项目 | 通过标准 |
|---|---|---|
| 离线名称校验 | 同文件重复键、跨文件覆盖、两个标准 ID 同名、别名抢占、大小写冲突、跨项目、隐藏和退役占位、非法字符、悬空别名 | 逐项拒绝并指出双方归属。合法 K 与同名标准 ID、共享部署、原归属兼容升级与显式恢复通过 |
| 配置发布 | 两个候选同时新增同名、基线失效、快照缺项或损坏、同目录混用不同版本的快照、回退后复用新名 | 只有一个有效发布，错误版本拒绝加载，失败不覆盖现役配置。回退恢复配套能力且不释放名称 |
| ID 与部署参数 | 同 ID 改上下文或量化规格、仅修改 `revision`、退役后以不同参数恢复、同一规格换卡或扩缩容 | 仅接受经显式替换且验收通过的部署变更。仅换卡或扩缩容不改变能力 |
| 平台更新 | 原 ID 新增 `seed`、调整请求体上限、纯平台发布时 OCR 为零副本、API 重启 | 复用已验收的部署结果，按实际规则重建。快照内容与候选校验逻辑一致，重启后无需联网重建。只更新能力描述不改变任务指纹 |
| 列表与鉴权 | 同项目不同凭据、撤销、未知、隐藏、未就绪、目标拒绝、上游超时或重复 ID、已停用名和大小写变体 | 合法目录下列表无重复。对每个可见项查详情得 200 且四字段一致，五组兼容输入与标准响应相等。不可见目标统一 404，凭据错误和依赖故障按表区分 |
| 协议回归 | 对五款模型逐入口比较必填、选填、互斥、默认值、图片来源、流式、期限、幂等头和结果读取。测试边界值及越界值 | 推荐请求能通过真实校验函数，越界不被错误承诺。重点测 9B 的 2048、PP 三入口、文档 DPI 和不同来源限制 |
| 部署验收 | `n_ctx`、`max_model_len`、缺失、冲突、非法类型、未知键和私有字段，首次未验收的离线模型 | 首次无可靠上下文时省略该字段。已核实的值不能被异常数据覆盖。无部署验收依据的模型不得公开，快照无原始元数据与凭据 |
| 连续查询 | 先成功，再分别撤权、下线、重建同参数路由、模拟上游故障或附带变化的 `meta` | 下一次按当前授权和目录返回，`created` 跟随列表，扩展不受临时元数据影响。每次成功只调用 1 次普通 `GET /v1/models` 和 1 次 `GET /token-auth`，0 次 `with_meta=true`、0 次推理，不创建任务和收据 |
| SDK、OpenAPI 和边缘 | Python 默认及严格解析、Node.js、404 映射、JSON/YAML 一致性、单段路径、编码斜线、查询参数、旧路由 | 扩展字段保留，旧 [CAP-001/002](../../e2e/cases/access.py) 通过。边缘不放开管理 API，多段路径及旧能力接口均拒绝 |
| 测试环境 | 同凭据对照 GPUStack、列表及详情，再换受限凭据复测，记录版本、时间、HTTP 状态、响应大小和请求 ID | 用在线 Qwen 验证两类上下文字段。停用 OCR 只能验不可见，待正常恢复后补三款成功路径，不能据模拟结果登记为实机通过 |

**回滚**。出现越权、错误目标、快照与实际校验不符或既有接入回归，先关闭详情路径。以目标版本的镜像、配置、目录和配套快照重新预检，保留期间新增的名称归属、部署验收历史和已受理任务。核对当前授权与容量策略，不恢复已撤销权限。若目标版本没有快照，保持详情关闭。成套切换后复核各角色摘要、列表、推理、收据及旧路径状态。无数据库迁移，不改变 GPUStack 路由。

<a id="verification"></a>
### 5.3 切换前的隔离验证（2026-12-18）

**结论**　[模型详情接口](../../maas_platform/api.py)与[发布工具](../../scripts/maas/publish_models.py)已完成开发。已在独立进程验证候选接口与真实 GPUStack 的交互。这一轮未切换在运行的服务。后续发布和实机结果见[第 5.4 节](#live-acceptance)。

| 范围 | 方法和结果 |
|---|---|
| 名称、快照、协议、查询 | [目录校验](../../tests/maas/test_model_registry.py)、[目录消费者](../../tests/maas/test_model_name_records.py)、[验收和发布](../../tests/maas/test_model_publication.py)、[五款协议](../../tests/maas/test_model_detail_protocols.py)、[逐次鉴权](../../tests/maas/test_model_discovery.py)共 122 项通过。覆盖并发发布、错版拒绝、离线重建、禁止本地驱动接管原 GPU 模型 ID、回滚旧快照时保留后来核实的上下文。 |
| 服务与历史数据 | 在专用 PostgreSQL 16.16 测试库执行 `tests/maas` 与 `tests/e2e`，1,717 项通过，1 项跳过。包含数据库中断恢复、备份还原、历史收据和幂等性。全量运行后补入的两项边界回归计在上一行，各组结果有重叠。跳过项依赖 GPUStack，已在 2.2.3 环境用原测试方法及序列化函数单独核对 `ModelUpdate`，通过。 |
| 客户入口与 SDK | [边缘配置](../../deploy/maas/edge.nginx.conf)和[配置示例](../../deploy/maas/edge.nginx.conf.example)分别用 Nginx 1.28.2 和 Uvicorn 0.34.2 运行。模拟 GPUStack，各通过 38 个路径与方法检查、9 个 [E2E 用例](../../e2e/CATALOG.md)。Python SDK 2.54.0 默认与严格解析、Node.js 7.77.0 均能读取 Qwen4 和 PP-OCRv4 的标准名、兼容名及 404。[OpenAPI 校验](../api/OPENAPI.md#生成和校验)通过 13 个操作、174 个示例，JSON 和 YAML 可重复生成。 |

**真实上游验证**　北京时间 2026-12-18 11:42，GPUStack 2.2.3。独立进程加载候选代码，使用测试环境的模型目录和一套推理凭据。旧目录预检得到 6 个逻辑模型、10 个名称，没有冲突。隔离发布使用测试权重标识和离线 OCR 测试记录，仅验证流程，不作为正式部署凭据。三款 Qwen 的上下文来自真实验收查询，客户列表、目标鉴权均经真实 GPUStack。验证过程未发起推理，也未访问现役业务数据库。候选列表与原服务列表的两项内容逐字段一致。

| 详情目标 | HTTP | 响应字节 | 请求 ID |
|---|---:|---:|---|
| Qwen4 Q4_K_XL | 200 | 1,028 | `req_1fcde9d163d64eba95d59beb70ddd9d1` |
| Qwen3.5-9B | 200 | 715 | `req_1dd0137c3e5541c4a6da859522a7e925` |
| PP-OCRv4 | 404 | 134 | `req_1b788b34254849ea9ca77307432808fa` |
| OvisOCR3 | 404 | 134 | `req_ddafd28b909745b1b02f86ac8a537307` |
| Unlimited-OCR-2 | 404 | 134 | `req_bedc05c2cade4ee7bde06128e5e0779f` |
| 隐藏测试款 | 404 | 134 | `req_f39a997bdf3c43f391b1c0880ccfb6a6` |
| 未知名称 | 404 | 134 | `req_9ac395dde55e450ebf99e94b878e1bd3` |

两次成功查询各发出一次普通 `GET /v1/models` 和一次 `GET /token-auth`。Qwen4 的上下文长度为 33,792 个 token，完整响应与示例一致，Lite 查询得到相同结果。9B 的上下文长度为 2,048 个 token。表中五次不可见查询均只读取了一次普通目录。将隔离副本中的凭据授权缩小到 9B 后，列表只剩 9B，Lite 返回 404。未更改现役授权。

<a id="live-acceptance"></a>
### 5.4 测试环境发布与实机验收（2026-12-18，北京时间）

**发布版本**　源代码 [15fddbe9](https://github.com/WTaoGitHub/cybercafe-maas/commit/15fddbe9e281f5ea45997893b90001360705302b)，GPUStack 2.2.3。按[发布手册](../../deploy/maas/MODEL-ONBOARDING.md#publish-models)生成首版，发布摘要 `a3b7fe80f2709051e8b2657804a0a07ca723691351569d5afeb377140bb12d94`。28 个数据库迁移文件与已执行摘要完全一致。

- 逐项比对六个 GPUStack 部署、引擎版本、镜像摘要、启动参数、环境配置与路由目标。每条路由均为 `authed`，仅一个目标，权重为 100。三款 OCR 逐一通过 GPUStack 自动调度临时恢复。六个模型都用本次实际目录、目标授权及元数据生成验收记录，未复用隔离测试的占位值。
- 核对 [Q4_K_XL 文件摘要](https://github.com/WTaoGitHub/cybercafe-maas/issues/130#issuecomment-7688159277)、[IQ4_XS 及其余部署清单](../../deploy/gpustack-models/README.md)。PP 使用包含权重的镜像摘要，Ovis 和 Unlimited 使用已验收的模型提交。9B 使用动态 FP8，原部署未固定权重提交。GPUStack 模型文件记录创建于 12 月 8 日，大小 14,026,883,299 字节，与当时 [ModelScope 来源版本](https://modelscope.cn/api/v1/models/RedHatAI/Qwen3.5-9B-FP8-dynamic/repo/files?Revision=f6152a52c9db1bf564a704ae2b2c1091b9cddb0b&Recursive=true) 的完整清单吻合。记录该提交作为来源依据。未读取 worker 本地文件重算摘要，重新下载前须核对版本。
- 比对历史目录、任务、同步调用、用量收据和冻结记录。登记 10 个在用名称和 1 个[已退役的试点名称](../../deploy/maas/INFERENCE-QUARANTINE.md) `ocr.pp-witness-canary`，无冲突。API、执行器、容量观察器及日报共用同一版目录和名称记录，API 另挂载能力快照。

**客户入口**　从测试客户端网络访问现役 Nginx，按模型轮流就绪的时段核验。表中均为单次成功查询。标准名与兼容名返回相同内容，列表四字段逐项相等。接口返回 `Cache-Control: no-store`，不含上游元数据。

| 模型 | HTTP | 响应字节数 | 请求 ID |
|---|---:|---:|---|
| PP-OCRv4 | 200 | 1,138 | `req_5de754cb9b3e48339c4ea31300704da8` |
| OvisOCR3 | 200 | 896 | `req_ec051c78ad9c4db08482d13821dec09f` |
| Unlimited-OCR-2 | 200 | 961 | `req_a762f4fdd3bc48fbbfc9f6dcbb515dc9` |
| Qwen3.5-9B | 200 | 715 | `req_217dfde376624dac84d7dfedfa3d10e3` |
| Qwen4 Q4_K_XL | 200 | 1,028 | `req_888c830a0dac469f85f1ae42a13fc4e0` |

**调用与授权**

- 用[固定图片和双页 PDF](../../tests/maas/fixtures/README.md)提交任务，按详情的 `task_result.path` 查询，PP 和 Unlimited 取 `/result`，Ovis 取 `/result/text`。三款成功任务均执行一次。使用原键与兼容名提交相同内容，均返回 200 和原任务 ID。核验文字顺序、两页计数、内联结果、下载文件、任务收据与按用量 ID 读取的收据。9B 和 Lite 的 Chat、Lite 的 Responses 均成功并可读取收据。
- 两个独立非管理员推理密钥分别绑定不同测试项目，MaaS 本地授权范围相同。受限密钥在 GPUStack 普通列表中仍看到多个模型，但目标鉴权只对 9B 返回 200。MaaS 列表只列 9B，详情四字段一致。无权访问的标准名、兼容名、另一项目的任务、结果文件和收据均返回 404。保留绑定并在 GPUStack 撤销该密钥，目标鉴权返回 401，MaaS 的列表与 9B 详情均由 200 变为 403。旧路径、错误方法、非规范路径和多余查询参数均被入口拦截。
- **冷启动观察**　OvisOCR3 已被 GPUStack 列出并通过鉴权，详情可查，但 12:08:22 提交的首个图片任务遇到上游 503。任务失败，执行情况记为 `UNKNOWN`，未自动重放，未生成成功收据。GPUStack 日志显示服务于 12:09:39 完成启动。随后用新幂等键、内联图片及显式文本格式提交独立任务并验证通过。详情只描述调用能力与当前可见性，无法保证下一次推理成功。[#147](https://github.com/WTaoGitHub/cybercafe-maas/issues/147) 已为 OvisOCR3 启用 GPUStack 原生 `/health` 检查。[现役模型两轮验收](../../results/ovisocr3/20261218-cold-start/REPORT.md#live-fix)均确认启动期间详情返回 404、任务未提前派发，就绪后首次推理成功。

**恢复和清理**　切入验证配置与恢复原绑定的两次派发暂停分别为 8.35 秒和 7.32 秒。最终维护代次为 447，已恢复接单。原有三款 Qwen 实例未重建，三款 OCR 恢复为零副本，公开列表为 9B 和 Q4_K_XL，隐藏款及离线 OCR 详情均返回 404。保留既有副本调节暂停状态和历史记录。检查四个角色的挂载与摘要、API 健康、单一执行器和日报更新。已移除专用测试身份、测试数据及临时副本。

<a id="external-id-acceptance"></a>
### 5.5 Qwen 对外 ID 切换验收（2026-12-18，北京时间）

按 [#141](https://github.com/WTaoGitHub/cybercafe-maas/issues/141) 完成[两款 Qwen 的映射](../api/README.md#qwen-模型-id)。第 5.4 节记录切换前的首版验收。现役测试环境已停止接受原输入名 `Qwen4-35B-A3B-Lite`，保留内部 ID 输入。

**发布与回退**　以原现役版本 `aec03efe` 为基线，仅叠加 `616e5ac7` 的 MaaS 运行时代码和映射。预检只升级这两个模型的名称和配套快照，未增删模型，GPUStack 部署、路由和计量存储保持不变。新目录摘要前缀为 `f8e3384791b9`。切换前用旧镜像生成并预检保留名称占位的回退目录 `664ffd7ea87a`。切换时等待在途请求清空，更新 API、执行器、容量观察器和日报服务。两个就绪模型通过恢复探针，约 10 秒后恢复接单。核对四个服务的映射、目录和名称记录摘要，另核对 API 能力快照。

| 验证范围 | 结果 |
|---|---|
| 模型列表和详情 | 列表仅展示两个对外 ID。每款模型分别以内部和对外 ID 查询，详情一致。旧 Lite 的详情、Chat 和 Responses 均返回 404，收据筛选为空。 |
| [推理矩阵](../../tests/maas/fixtures/verify_external_model_ids.py) | 两款模型分别使用内部 ID 和对外 ID，调用 Chat 和 Responses 的流式与非流式接口。隔离环境与现役 MaaS 各 16 次成功。每轮 8 个流中的 28 个模型字段、8 个非流式响应均为当前对外 ID。 |
| 用量和历史记录 | 每轮 16 张收据逐笔核对，列表和单笔一致，内部 ID 和对外 ID 筛选结果一致。现役另按模型各抽查一张切换前收据，与库内数据只差展示的 `model`。按请求 ID 和执行记录逐笔匹配并清理现役验收数据，复查无残留。 |
| 运维与日报 | 现役 `in_flight_by_model` 采样观察到两个对外 ID。40 份已封存日报均无这两款模型的逻辑 ID，逐份比对封存内容无变化。在隔离库构造包含两款模型的日报，验证 `logical_model_name` 返回对外 ID，部署标识及原始记录不变。 |

**验证边界**　实机推理经现役 MaaS 本机 API 和 GPUStack 完成。控制机访问下游专用入口超时，未验证下游网关的转发与计价。仍转发旧 Lite 的调用方需要更新映射。

<a id="nvfp4-5070"></a>
### 5.6 Qwen4 NVFP4 接入验收（2026-12-28，北京时间）

[接入任务 #166](https://github.com/WTaoGitHub/cybercafe-maas/issues/166) 复用 [GPUStack 2.3.1 已部署的 5070 双路实例](../../results/qwen4-video-20261214/NVFP4-5070-G-REPLAY.md)。MyMacbook 核对新 PC 上的 NFS 权重摘要、引擎参数和鉴权路由，使用现役 MaaS 镜像叠加 [ID 映射](https://github.com/WTaoGitHub/cybercafe-maas/commit/2ecdd572) 和 [多模态适配器](https://github.com/WTaoGitHub/cybercafe-maas/commit/ca2ec838)。候选目录只新增 NVFP4。保留旧模型的授权、能力快照内容和容量。发布摘要前缀为 `bc41c2654dbd`，回退目录为 `f2ca91ca7d00`，回退保留新增名称归属。

10:46:09 暂停接单，在途为零。API、执行器、容量观察器和日报服务加载同一目录。确认每个就绪副本 2 路、全站同步额度从 24 增至 26 后启用新策略。三款在线模型均通过恢复探针，10:46:15 恢复接单。

复测使用有权限的 MaaS 私网测试客户端，给每笔请求设置唯一的 `X-Request-ID`。Chat 使用 [OpenAPI](../api/OPENAPI.md) 的 `visionNVFP4` 双图示例，Responses 使用 `visionSchema` 并替换模型名。分别以内部和对外 ID 调用流式和非流式，流式 Chat 设置 `stream_options.include_usage=true`。并发峰值为 2，8 次均返回 HTTP 200，正文 JSON 均正确识别蓝、红顺序。两种名称查到相同详情，响应及流式事件使用对外 ID。按请求号查得 8 张独立收据，逐笔查询及两种名称筛选均一致，输入输出 token 与推理结果相符。两个接口各申请 33,792 个输出 token，均因加上输入后超出上下文而返回 400，未计量。

本次沿用已就绪的 GPUStack 副本，未重建副本或验收下游公网网关。已按请求号和执行记录清理本轮验收数据，保留维护事件和原有历史记录。

<a id="nvfp4-g48-s3"></a>

### 5.7 NVFP4 原位替换为 G48-S3（2026-12-30，北京时间）

MyMacbook 发起，新 PC 通过 GPUStack 2.3.1 将 [G 组](https://github.com/WTaoGitHub/cybercafe-maas/blob/a9a4db840fdc654453ef1186ae23623ed267d747/deploy/gpustack-models/models/qwen4-35b-a3b-nvfp4-5070.yaml)替换为 [G48-S3](../../deploy/gpustack-models/models/qwen4-35b-a3b-nvfp4-5070.yaml)。保留同一模型、鉴权路由、凭据绑定、对外 ID 和 Basalt v0.11.0-cu130。权重摘要与[原记录](../../results/qwen4-video-20261214/NVFP4-5070.md)一致。

- 14:24 暂停 NVFP4 池并确认无在途请求。GPUStack 按 5070 通用标签自动选到 worker 10，启动日志显示从只读 NFS 加载，单路 49,152。就绪后模型和路由的 `n_ctx` 均为 49,152。
- MaaS 目录从 `30cee5621f84` 切换到 `17bac668deff`。仅替换 NVFP4，其他六项验收记录和全部名称归属保持不变。14:28:22 暂停全站并排空，解除临时限额。API、执行器、容量观察器和日报服务核对挂载内容后，按每个 NVFP4 就绪副本 1 路启用策略。当时全站额度由 24 降为 23。三个在线模型恢复探针通过，14:28:36 恢复接单。
- MaaS 私网客户端查询两个名称得到相同详情，匿名查询返回 401。Chat 和 Responses 使用上节双图示例，均返回 200，按顺序识别出蓝、红。另一次 Chat 输入 46,029 token，输出 2 token，返回 `OK`。按请求号核对三笔最终收据后清理本次验收数据。
- [150 窗结果](../../results/qwen4-video-20261214/NVFP4-5070-G48-S3.md)来自上线前独立部署。本次未复跑整批、一小时混合压测或下游公网验收。已完成回退预检。回退时先暂停并排空目标池，经 GPUStack 恢复旧 G 清单，核对双路 33,792 后再按[原位替换流程](../../deploy/maas/MODEL-ONBOARDING.md#原位替换与独立新增)回退目录和容量策略。
