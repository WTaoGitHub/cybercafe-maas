# MaaS 模型详情与模型 ID 唯一性

2026-12-18 · [E14 多模型 API](ENHANCEMENTS.md#e14-multimodel-api) · [Issue #146](https://github.com/WTaoGitHub/cybercafe-maas/issues/146) · **设计已采纳，未实现、未上线**。当前接口以[客户手册](../api/README.md)为准。

**一个可调用名称只能归属一个 MaaS 逻辑模型。每个逻辑模型只有一个对外 ID。** 客户从列表选 ID，按 ID 获取模型的调用方式、参数名称和主要限制，再把详情返回的 `id` 填入推理请求的 `model`。旧客户端可继续提交公开兼容名。

| 操作 | 回答的问题 | 约定 |
|---|---|---|
| `GET /maas/v1/models` | 当前凭据能看到哪些模型？ | 保持 [#90](https://github.com/WTaoGitHub/cybercafe-maas/issues/90) 的四字段列表、排序和空列表行为 |
| `GET /maas/v1/models/{model_id}` | 已知这个名称，怎样发起一次有效调用？ | 单个模型对象，支持 OpenAI SDK `models.retrieve()`，附精简扩展字段 |
| [OpenAPI](../api/OPENAPI.md) 与模型指南 | 怎样构造消息、处理嵌套参数和解析事件？ | 继续由各协议文档说明，详情不内嵌 Schema 和示例 |

[完整 Qwen4 响应](examples/model-detail/qwen4.json) · [完整 PP-OCRv4 响应](examples/model-detail/pp-ocrv4.json) · [名称校验](#names) · [迁移和验收](#rollout)

## 1. 请求与可见性

```http
GET /maas/v1/models/Qwen4-35B-A3B-Lite HTTP/1.1
Authorization: Bearer <MAAS_API_KEY>
Accept: application/json
```

- 接受一个区分大小写的标准 ID 或已公开的兼容名。例中的 Lite 与 `qwen4-35b-a3b-ud-q4-k-xl` 在相同目录、权限和上游状态下返回相同内容。只按名称精确查找，不做模糊匹配、自动转小写或按 GPUStack 数字 ID 查找。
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
detail = client.models.retrieve("Qwen4-35B-A3B-Lite")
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
| 503 | `BINDING_INVALID`、`MODEL_CATALOG_INVALID` | 本地绑定、目录或能力定义不完整或有歧义，需修复配置，禁止使用旧授权兜底 |

除上表可重试的上游故障外，`retryable=false`。凭据认证先于模型存在性判断。上游成功返回空列表与请求上游失败要分开处理。

## 2. 成功响应

保留 [ListedModel](../../maas_platform/schemas.py) 的顶层四字段。以此为基类声明详情响应的扩展字段，并在序列化时省略不适用的可选字段。直接用原列表项类型序列化会丢失扩展字段。列表仍只返回四字段。

| 字段 | 类型与含义 |
|---|---|
| `id` | 字符串，标准对外 ID。别名请求也返回标准 ID。历史 OCR 任务和收据仍可使用原逻辑名 |
| `object`、`created`、`owned_by` | 固定字符串 `model`、GPUStack 路由创建时间（Unix 整数秒）、上游提供的归属字符串。与同一状态下的列表项逐值相同 |
| `input`、`output_formats` | 非空字符串数组，表示可用输入种类和输出格式。格式名描述客户收到的数据，`ocr_json` 表示含文字与行信息的 OCR 对象 |
| `limits` | 当前模型适用的正整数上限、默认值和媒体类型。未知值省略，缺失不表示零或无限制 |
| `endpoints` | 以完整 MaaS 路径为键的非空对象。每项均为 POST，未列出的推理入口不支持 |
| `task_result` | 仅异步模型提供。用提交返回的 `id` 替换 `path` 的 `{ident}`，GET 查询，`status=SUCCEEDED` 时按 `result_pointer` 读取，未内联时沿用已有文件下载流程 |

**每个入口的参数**。下列字段仅对其所在入口生效。路径如 `text.format` 表示嵌套 JSON 属性，客户端应构造 `{"text":{"format":{"type":"json_object"}}}`，不能把点号原样作为字段名。

| 字段 | 规则 |
|---|---|
| `mode`、`streaming` | `sync` 或 `async`、是否可传 `stream=true`。支持流式时默认仍为非流式 |
| `required`、`optional` | 必填字段和可调选项的名称数组。固定为关闭的选项、兼容旧拼写和完整类型约束留在协议文档。可选列表缺失等同空数组 |
| `exactly_one_of`、`at_most_one_of` | 前者必须恰好一个有效值，后者至多一个。与必填条件同时成立。两个输出上限都不传时使用默认值 |
| `image_source`、`image_roles` | `data_url` 表示内嵌图片。角色数组限制哪些消息可放图。异步任务直接按互斥输入字段选择来源 |
| `idempotency_key_required` | 异步入口是否强制提供 `Idempotency-Key`。可选时仍建议首次提交前生成并在同一请求重试时复用 |
| `fixed_task_timeout_seconds`、`default_task_timeout_seconds` | 异步任务固定期限或可覆盖的默认期限，二者互斥。自受理起包含排队、执行、重试和结果保存 |
| `json_string_at` | 成功响应内需要二次 JSON 解析的字符串位置。它和 `result_pointer` 均采用 JSON Pointer，例如 `/choices/0/message/content`。先检查字段存在及类型，不能将缺失当作空结果 |

**限制的计算口径**。字节均为 B，时间均为秒，图像像素按宽 × 高计算。

- `max_request_bytes` 是含 Base64 开销的完整 JSON 请求体上限，取应用与受控入口已知上限的较小值。`image_types`、`max_images`、`max_total_image_bytes`、`max_pixels_per_image` 分别约束静态图片类型、单次张数、解码后文件合计字节及单张像素。上传文件与 URL 来源另受各自入口约束。
- `context_window_tokens` 表示输入与输出合计可用的上下文长度。token 是模型处理文字或图片时使用的计数单位。`max_output_tokens` 限制可申请的输出长度，`default_output_tokens` 是省略时的有效值。Qwen4 申请 8,192 时，输入和模板最多占 33,792 − 8,192 = 25,600。长输入、超时和提前结束都可能缩短实际输出。
- `execution_timeout_seconds` 是同步推理时限或异步单次执行预算。同步取 `min(max_runtime_s, 120)`，流式分片不重置。异步还受任务剩余期限约束。若同模型两种模式的预算将来不一致，公共层省略该字段，分别写入入口，禁止将一个入口的值套给另一个。

**兼容与体积**。不提供 `alias` / `aliases`、额外展示名、完整 Schema、请求示例、实时容量、价格或内部部署信息。扩展字段允许向后兼容地增加，客户端应忽略未知字段。Python SDK 可读 `model_extra`，Node.js 在运行时保留扩展，TypeScript 需自定义扩展类型。两份示例按紧凑 UTF-8 序列化分别为 1,028 和 1,138 字节，较移除三个标准字段的版本各增加 60 字节。文件为便于阅读保留缩进。此大小用于回归对照，不截断合法响应。

## 3. 从现有实现生成能力

### 3.1 读路径

复用[列表处理](../../maas_platform/api.py)、[鉴权连接器](../../maas_platform/auth.py)和[适配器注册表](../../maas_platform/adapters.py)。每个请求使用同一份已验证目录和名称索引。列表与详情共享候选筛选和目标授权函数，详情无需遍历所有模型逐个鉴权。

1. 使用现有 `bearer_key`，在 `authenticate_with_model_response` 增加默认关闭的元数据选项。详情使用当前推理凭据调用一次 `GET /v1/models?with_meta=true`，同时获得身份和目录。列表及其他请求保持原行为。避免先调用一次 `identity` 再重复取目录。
2. 按原有严格类型校验列表信封和四个标准字段。只在内部读取可选 `meta`。按 GPUStack 完整路由名建立索引，发现相同 `id` 的多行就报错，避免字典静默覆盖。内部路由名可含组织前缀，不能截取末段匹配。
3. 用已验证的精确名称索引把输入解析为目录键。按目录、展示策略、凭据绑定及 `upstream_model` 查找目标。未命中返回统一 404。不能直接用客户输入构造上游路由或拼接上游 URL。
4. 仅对命中项调用一次 `authorize(who, catalog_name, model)`。沿用现有方式复查绑定有效性并以目标路由名请求 `GET /token-auth`。只转换模型级拒绝，保留凭据撤销和网络异常。成功路径共两次上游 GET。
5. 从列表项复制四字段并换成标准对外 ID。合并协议定义、运行配置和允许使用的元数据，按详情类型序列化。缺少必要的协议定义应在发布前拦截，运行时若发现则返回 503，不能伪造空能力或静默减少列表项。

调用边界遵循 [E8 清单](ENHANCEMENTS.md#e8-231-interaction-boundary)。不使用管理密钥、管理接口、宿主机状态或引擎直连。只复用进程内静态协议定义，不缓存跨请求授权、就绪状态和最终响应。无需新数据库表、额外常驻进程或 GPU。升级 GPUStack 时重验上述两个原生接口。

### 3.2 数据来源和缺失值

2026-12-17 在 GPUStack 2.2.3 用同一凭据对照，普通列表和带元数据列表各返回 3 款 Qwen，四个标准字段相同。MaaS 过滤隐藏测试款后返回 2 款。三款 OCR 当时均为零副本，管理面留存值不能充当在线能力。PP 示例的 `created` 沿用公开规范的示例值，恢复就绪后按真实列表取值。

| 信息 | 唯一来源与生成规则 |
|---|---|
| 身份、别名和授权 | [名称映射](../../maas_platform/model_ids.py)、有效目录、凭据绑定、GPUStack 目录及鉴权。服务端不输出上游路由或别名清单 |
| 上下文长度 | 仅对语义已验收的生成模型读取 `meta.n_ctx` 或 `meta.max_model_len`。前者在 Qwen4 实测 33792，后者在 Qwen3.5 实测 2048。仅接受正整数，排除布尔值。两者都有时须同值。缺失、无效、冲突或不能确认路由各目标一致时省略该字段，记录原因，不影响其他字段。不得从输出上限、宣传值或旧副本信息猜测 |
| 入口与流式能力 | 从 [SyncIngress](../../maas_platform/sync_ingress.py) 现有的逻辑名、驱动及协议条件提取共同判断，异步入口复用适配器与 `/ocr` 专属条件。不能按 GPUStack 的 `llm` 分类推断 |
| 入参和格式 | 由 [Chat](../../maas_platform/chat_connector.py)、[Responses](../../maas_platform/responses_connector.py)、[OCR](../../maas_platform/ocr_connector.py)、[快捷 OCR](../../maas_platform/consumer_ocr.py)、[任务](../../maas_platform/schemas.py) 的请求类读取类型、必填项和默认值。把现有校验函数中的模型条件、互斥组、有效默认值抽成可共享常量或纯函数，供校验、详情和 [OpenAPI 导出](../../scripts/api/export_openapi.py)共同使用 |
| 资源及时间限制 | [部署配置](../../maas_platform/config.py)、[请求体中间件](../../maas_platform/limits.py)、图片校验、[任务受理逻辑](../../maas_platform/service.py)及每个目录项的 `max_runtime_s`。按来源和协议计算实际限制 |
| 结果读取 | 每种协议维护一次结果提取方式。复用任务查询路径与结果结构，成功任务才解析结果。仅同步 OCR 声明二次解析位置 |

**避免重复维护**。按协议复用定义，模型只选择已支持的协议和必要差异。Pydantic 能提供字段声明，但无法自动输出业务判断。例如通用 Responses 类型允许 8192，9B 校验只允许 2048。PDF 类型允许 72–300，实际仅接受 150 或 200。两处都取最终生效规则。不得运行时读取静态 OpenAPI、解析中文说明、扫描源代码或为每款模型维护独立的响应 JSON。两份示例仅用于文档与回归。

### 3.3 首批五款公开模型

下表定义目录可见时的输出。模型的输入形式或输出格式若因入口而异，按入口声明差异，不能把某一入口的特性扩大到所有入口。未使用的图片、PDF、生成参数和异步结果字段均省略。

| 模型 | 入口及关键差异 | 主要限制与结果 |
|---|---|---|
| [Qwen4 Q4_K_XL](../api/MULTIMODAL.md) | 同步 Chat 和 Responses，均可流式。Chat 只允许 `user` 图片，Responses 允许 `user` 和 `assistant` 图片。两者支持 `seed`、文本、JSON 对象和指定结构的 JSON | [完整示例](examples/model-detail/qwen4.json)。最多 60 张内嵌图片，合计 10 MiB，单张 2000 万像素。输出默认 512，最大 8192，执行上限 120 秒 |
| [Qwen3.5-9B](../api/TEXT.md) | 同步 Chat 和 Responses，均可流式。仅文本。沿用 Qwen4 的基础字段，移除图片、`seed`、`response_format` 与 `text.format` 等可调项。只有 Chat 增加 `min_tokens` | 输出默认 512，最大 2048，执行上限 60 秒。Chat 的两种输出上限仍互斥 |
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

**在同一 MaaS 服务的全部项目、凭据和集群之间，全局保留每个名称。** 发布以目录键 `K` 作为逻辑模型的稳定归属。一个逻辑模型可以有多个输入名，但只有一个标准 ID。多个逻辑模型也可以依照现有容量规则共用同一部署。GPUStack 路由、数字部署 ID、副本数、worker 和模型版本 `revision` 都不参与名称归属判断。

| 目录键 K | 标准对外 ID | 另外接受的公开输入名 |
|---|---|---|
| `ocr.default` | `PP-OCRv4` | `ocr.default` |
| `ocr.ovisocr3` | `OvisOCR3` | `ocr.ovisocr3` |
| `document.unlimited-ocr-2` | `Unlimited-OCR-2` | `document.unlimited-ocr-2` |
| `qwen3.5-9b-fp8` | 同 K | 无 |
| `qwen4-35b-a3b-ud-q4-k-xl` | 同 K | `Qwen4-35B-A3B-Lite` |

另有隐藏测试款占用其目录键。按当前代码核对，6 个逻辑模型共占用 10 个不同拼写。这个计数用于初次迁移对照，不写死在加载器里。

- **名字格式**。建议新名称采用 1–128 个 ASCII 字符，完整匹配 `[A-Za-z0-9][A-Za-z0-9._-]{0,127}`。推荐小写、连字符分隔，按需包含系列、版本、规模和量化规格。保留现有大小写。不得自动截断、去空格或拼接路由前缀。上游路由可单独存放完整名称，例如带组织前缀的路由无需用作客户 ID。
- **登记时忽略大小写检查冲突，调用时区分大小写**。`pp-ocrv4` 不可新增，查询它也不会自动命中 `PP-OCRv4`。同一归属下完全相同的 K 与标准 ID 只占一份名称。重复书写同一别名、别名形成链或环、仅大小写不同的第二个名称均拒绝。
- **保留和可调用分开**。K、标准 ID、公开兼容名、隐藏或本环境未启用的静态声明、已退役名全部占位。只有当前有效的标准 ID 和显式允许的公开输入名进入详情查找表。不能因为某个字符串是内部键、上游路由名或容量池名就自动对外开放。
- **升级与替换**。扩缩容、换卡或兼容的引擎升级保留 ID。必须并存的版本和独立量化规格使用新 K 和新 ID。兼容升级仍按 [模型接入流程](../../deploy/maas/MODEL-ONBOARDING.md)更新 `revision` 并处理在途任务。新模型不得冒用退役模型的名称。

### 4.2 一次校验，生成两种索引

在 [model_ids.py](../../maas_platform/model_ids.py) 及 [Settings.catalog()](../../maas_platform/config.py) 周围提供无网络副作用的公共校验函数。输入为候选完整目录、原始名称声明、保留记录和上一版归属。输出为按拼写精确解析的名称索引和按 K 取得标准 ID 的索引。校验过程中另建忽略大小写的占用表。

1. **解析时拒绝重复键**。用 `json.loads(..., object_pairs_hook=...)` 逐对象拒绝重复键，包括条目内的重复字段。合并多份目录前分别保留键来源，拒绝重复 K。静态映射以有序声明逐条读入并验证，完成后再生成现有的正向和反向字典。先做字典合并会丢失冲突证据。
2. **校验声明**。默认标准 ID 等于 K，存在显式映射时使用映射值。每个 K 只能声明一个标准 ID。别名直接指向已声明的 K。本环境缺席的已知模型可以保留完整声明，不产生查询结果。无已知归属的悬空别名拒绝。绑定和容量策略仍使用 K，不把别名展开为新权限。
3. **登记所有名字**。对每条记录用小写 ASCII 名称查占用表。拼写相同且属于同一 K 的合法多角色合并，其他碰撞均输出两端来源和原因，阻止发布。对外 ID 必须能按精确拼写反查到原 K。
4. **比较版本**。新增、原归属升级、退役和恢复须有明确操作意图。新增命中任何已占名称即失败。升级必须基于原 K 和上一版摘要，不允许交换标准 ID、隐式抢占或在同一次更新中先删再复用。校验历史占位后才允许生成运行时索引。
5. **验证使用方**。列表、详情、推理输入和用量筛选共享同一归属关系，保留各自允许的输入范围。历史任务与收据仍按原 K 解析，不重写历史数据。名称映射不能改变幂等指纹、模型指纹或授权范围。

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

### 4.3 退役、并发发布与成本

- **保留记录**。以现有受控发布清单为载体，增加随版本保存的名称归属记录，至少保留原始拼写、原 K、角色和状态。有效名称由配置推导，退役时自动结转被移除的 K、标准 ID 和兼容名。保留项只占名，不自动恢复可见性或授权。保留历史用量查询所需的旧名映射。恢复须显式指向原模型并重新审核权限。若连原 K 都复用，单凭字符串无法区分升级与替换，因此发布审核必须核对模型身份和变更意图。
- **加载校验**。发布工具从清单生成只读的名称记录和目录摘要，随对应目录一起挂载。应用只读取这份最小数据，不读取运维发布清单或密钥。比较候选目录摘要、版本和重新生成的占用表，缺失或不符就拒绝启用。名称记录独立于模型执行配置，避免改变既有任务的模型指纹。
- **并发发布**。沿用受控配置发布流程，在同一部署域内序列化写入。取得发布锁后重新核对基线摘要，再校验合并后的全量配置和历史记录。摘要已变化则拒绝旧候选，重新合并后再检查。所有验证成功再切换，禁止多个工具各自改写运行目录。回滚时保留已分配名称的归属并集，避免旧清单抹去新预留。
- **成本**。当前由管理员发布静态目录。校验一次遍历全部名称，时间和内存均随名称数线性增加，不为单次详情查找新增数据库访问。仅做发布前检查会漏掉直接替换文件，故加载时也要检查。若未来出现多方并发在线注册，再评估事务式注册表和数据库唯一约束。首版不引入 UUID 或新注册服务。

<a id="rollout"></a>
## 5. 迁移、验收与回滚

### 5.1 实施顺序

1. **只读预检**。枚举全部实际目录、静态映射、绑定、容量配置和历史发布清单。输出冲突类别、名称、归属和文件位置，不输出密钥或私有路由。初建保留记录时核对历史任务、收据和已退役别名。若历史缺失，只能保证已核实范围和此后发布的唯一性，缺口由维护者核对后再签发基线。发现旧冲突先定归属、给新模型分配新名并通知受影响方，禁止静默重命名。
2. **先接入校验**。在目录生成、合并、发布检查、加载和服务启动时复用同一函数。核查 API、执行器、[准入](../../maas_platform/capacity_admission.py)、[观察器](../../maas_platform/capacity_observe.py)和[日报](../../maas_platform/gpu_daily_watch.py)等直接读目录的路径。启动发现冲突即失败。运行中读到损坏配置，依赖它的新请求停止受理，详情返回 503，执行器不得向歧义目标派发。不得借用旧授权继续服务。
3. **再开放详情**。提取共享可见性与协议规则，新增应用路由和精确边缘规则。同步 [OpenAPI 生成](../../scripts/api/export_openapi.py)、[校验脚本](../../scripts/api/validate_openapi.py)的 `{model_id}` 代换、操作总数和手册。建议 `operationId=getModel`，使用通用响应类型和两份示例。[现有公开范围测试](../../tests/maas/test_openapi_examples.py)继续生效，静态规范不重新枚举被移除的模型和参数。动态详情仅对有资格看到该模型的凭据生成。
4. **受控切换**。先验证候选版本，暂停受影响的接入并按既有流程排空涉及模型指纹变更的任务。同批切换配置、名称记录和消费者，按[单文件挂载约定](../../deploy/maas/control-plane/stacks/maas-core/README.md)重建受影响角色并核对一致性。应用就绪后开放边缘路由。单纯增加详情不需要重建推理副本。

### 5.2 验收清单

| 层次 | 必测项目 | 通过标准 |
|---|---|---|
| 离线名称校验 | 同文件重复键、跨文件覆盖、两个标准 ID 同名、别名抢占、大小写冲突、跨项目、隐藏和退役占位、非法字符、悬空别名 | 逐项拒绝并指出双方归属。合法 K 与同名标准 ID、共享部署、原归属兼容升级与显式恢复通过 |
| 配置发布 | 两个候选同时新增同名，失效基线，损坏的候选文件，回退后尝试复用新名 | 只有一个有效发布，失败不覆盖现役配置，回退不释放名称 |
| 列表与鉴权 | 同项目不同凭据、撤销、未知、隐藏、未就绪、目标拒绝、上游超时或重复 ID、别名和大小写变体 | 合法目录下列表无重复。对每个可见项查详情得 200 且四字段一致，四组兼容输入与标准响应相等。不可见目标统一 404，凭据错误和依赖故障按表区分 |
| 协议回归 | 对五款模型逐入口比较必填、选填、互斥、默认值、图片来源、流式、期限、幂等头和结果读取。测试边界值及越界值 | 推荐请求能通过真实校验函数，越界不被错误承诺。重点测 9B 的 2048、PP 三入口、文档 DPI 和不同来源限制 |
| 元数据与开销 | `n_ctx`、`max_model_len`、缺失、冲突、非法类型、未知键和私有字段 | 合法上下文值正常显示，异常可选字段省略。成功请求 1 次目录读取、1 次目标授权、0 次推理，不创建任务和收据 |
| SDK、OpenAPI 和边缘 | Python 默认及严格解析、Node.js、404 映射、JSON/YAML 一致性、单段路径、编码斜线、查询参数、旧路由 | 扩展字段保留，旧 [CAP-001/002](../../e2e/cases/access.py) 通过。边缘不放开管理 API，多段路径及旧能力接口均拒绝 |
| 测试环境 | 同凭据对照 GPUStack、列表及详情，再换受限凭据复测，记录版本、时间、HTTP 状态、响应大小和请求 ID | 用在线 Qwen 验证两类上下文字段。停用 OCR 只能验不可见，待正常恢复后补三款成功路径，不能据模拟结果登记为实机通过 |

**回滚**。出现越权、错误目标、列表与详情不一致或既有接入回归，先关闭新详情路径。停止候选配置推广，按变更范围恢复上一版镜像、目录、绑定和容量策略，保留名称归属历史与已受理任务。核对各角色摘要、原列表、推理、收据及旧路径状态。无数据库迁移，不清理历史记录，不改变 GPUStack 路由。

**已验证范围**。前期用 Python SDK 2.54.0 和 Node.js SDK 7.77.0 对模拟 HTTP 响应做过标准字段、扩展、别名和 404 测试。只保留 `id` 的旧版在 Python 严格解析下失败，补回另三个字段后两份样例通过。本文的接口、发布校验、边缘和环境验收仍待实施。
