# MaaS 客户 API 手册

[接入与认证](#接入信息) · [公共接口](#接口列表) · [用量与收据](#用量与收据) · [错误处理](#错误格式与处理) · [OpenAPI 使用说明](OPENAPI.md) · [YAML](openapi.yaml) · [JSON](openapi.json)

<a name="7-模型列表与请求格式"></a>
<a name="3-同步推理与-ocr"></a>

## 按模型组接入

先用 [`GET /maas/v1/models`](#base-url) 查当前凭据可见的公开模型，再用[模型详情](#模型详情)获取调用入口、参数和限制。请求体和结果示例见下表中的指南。

| 模型组与调用示例 | `model` 完整名称 | 推理接口 | 输入与结果 |
|---|---|---|---|
| [多模态生成](MULTIMODAL.md) | `Qwen4-35B-A3B-Lite-EDL`、`Qwen4-35B-A3B-Lite-EDL-NVFP4` | Responses、[Chat](MULTIMODAL.md#chat-completions) | 文本可附图，返回文本或符合指定结构的 JSON |
| [纯文本生成](TEXT.md) | `Qwen3.5-9B-FP8-POA` | Responses、Chat | 纯文本，支持流式和非流式 |
| [通用文字识别](CONSUMER-OCR.md) | `PP-OCRv4` | Chat、`/maas/v1/ocr`、`/maas/v1/tasks` | 单张图片，返回文字、行坐标和置信度 |
| [单图信息提取](EXTRACTION.md) | `OvisOCR3` | `/maas/v1/tasks` | 单张图片和可选提示词，返回文本或 JSON 字符串 |
| [文档解析](DOCUMENT.md) | `Unlimited-OCR-2` | `/maas/v1/tasks` | PDF、PNG 或 JPEG，返回分页版面与 Markdown |

Chat 指 `/maas/v1/chat/completions`，Responses 指 `/maas/v1/responses`。**模型详情可查不保证推理可用。** 调用失败时按[同步推理的 429 和 503](#同步推理的-429-和-503)判断能否重试。

### Qwen 模型 ID

新接入请使用模型列表返回的对外 ID。模型详情查询、Chat、Responses 和用量筛选也接受对应的内部 ID，授权、并发额度和计量相同。

| 对外 ID（请求与响应） | 兼容的内部 ID（仅请求） |
|---|---|
| `Qwen4-35B-A3B-Lite-EDL` | `qwen4-35b-a3b-ud-q4-k-xl` |
| `Qwen4-35B-A3B-Lite-EDL-NVFP4` | `qwen4-35b-a3b-nvfp4-5070` |
| `Qwen3.5-9B-FP8-POA` | `qwen3.5-9b-fp8` |

无论请求使用哪一列，模型列表和详情的 `id`、推理响应和收据的 `model` 均返回对外 ID。流式 Chat 的每个分片（包括用量分片）和 Responses 事件中每个 `response.model` 也遵循此规则。原输入名 `Qwen4-35B-A3B-Lite` 已停用，请改用 `Qwen4-35B-A3B-Lite-EDL`。

<a name="31-异步-ocr-快捷入口"></a>
<a name="32-同步-chat-入口"></a>
<a name="8-pp-ocrv4-结果字段"></a>
<a name="ovisocr3-异步任务补充说明"></a>

### 按调用方式查找

- **单图识别**　希望当前请求直接返回文字时用 [PP-OCRv4 同步 Chat](CONSUMER-OCR.md#同步-chat)。需要任务 ID 时用[异步快捷入口](CONSUMER-OCR.md#当前异步接口)或[标准任务](CONSUMER-OCR.md#标准任务)。三种方式的[结果字段](CONSUMER-OCR.md#结果字段)相同，读取位置不同。
- **异步任务**　[OvisOCR3](EXTRACTION.md) 和 [PP-OCRv4](CONSUMER-OCR.md) 使用 `input.image`，[Unlimited-OCR-2](DOCUMENT.md) 使用 `input.document`。三者共用[提交](#异步任务提交)、[查询与取消](#任务查询与取消)、[文件下载](#get-maasv1artifactsident)。
- **兼容名称**　`PP-OCRv4`、`OvisOCR3`、`Unlimited-OCR-2` 依次兼容 `ocr.default`、`ocr.ovisocr3`、`document.unlimited-ocr-2`。新旧名称共享授权、容量和计量。异步任务和收据使用兼容名称。等价任务切换名称可沿用原幂等键。

<a name="33-同步文本-chat"></a>
<a name="流式响应"></a>
<a name="34-responses"></a>

### 文本生成协议对照

[`Qwen3.5-9B-FP8-POA`](TEXT.md#文本-chat) 和[两款 Qwen4](MULTIMODAL.md#chat-completions) 均支持 Chat 和 [Responses](RESPONSES.md)。同一模型的两种协议共享并发额度。流式响应通过同一连接逐段发送事件，需按协议判断是否成功结束。

| 协议 | 请求字段 | 非流式正文 | 流式正文 | 流式成功标记 |
|---|---|---|---|---|
| Responses | `input`、`max_output_tokens` | SDK 的 `output_text`，或读取 `output` 中的消息 | `response.output_text.delta` 事件的 `delta` | `response.completed` |
| Chat Completions | `messages`、`max_tokens` 或 `max_completion_tokens` | `choices[0].message.content` | `choices[0].delta.content` | `[DONE]` |

两种协议的非流式成功响应都可通过 `X-Usage-ID` 查收据。流式请求可[按请求号查询](#按请求号查询同步用量)，未传号时用[用量列表](#用量列表分页与对账)核对。

<a name="qwen-同步超时"></a>

### 生成模型同步超时

下面是这版模型配置的时限。请以当前服务 `GET /maas/v1/models/{model_id}` 返回的模型详情为准。

| 模型 | 两种协议的总执行时限 | 流式首次正文 | 流式正文停顿 |
|---|---:|---:|---:|
| `Qwen3.5-9B-FP8-POA` | 60 秒 | 30 秒 | 30 秒 |
| `Qwen4-35B-A3B-Lite-EDL` | 300 秒 | 120 秒 | 120 秒 |
| `Qwen4-35B-A3B-Lite-EDL-NVFP4` | 300 秒 | 120 秒 | 120 秒 |

MaaS 调用 GPUStack 时开始计算总时限，包含建立连接、发送输入、等待和读取结果。非流式请求可以用完整段时间等待最终响应。流式请求还要满足两个条件。

1. 在首次正文时限内收到第一段非空文本。等待响应头也计时。
2. 此后，每段非空正文都会重新计算停顿时限，直到收到终态。心跳、角色声明和空文本都不能延长等待。总时限始终从原来的起点计算。

例如，Qwen4 在第 260 秒收到正文后，最多再等 40 秒。客户端可读 `limits.execution_timeout_seconds` 获取总时限，在所用入口的 `streaming_timeouts` 中查看 `first_output_seconds` 和 `idle_seconds`。旧版目录可能省略分段时限。

客户端设置总超时时，请在模型时限之外为上传、等待准入和网络传输留出余量。输入处理和生成都耗时。若请求经常接近时限，可减少图片或历史消息，或调低 Chat 的 `max_completion_tokens`、Responses 的 `max_output_tokens`。

| 超时且无法确认推理结果的阶段 | 客户端收到的响应 |
|---|---|
| 非流式，或流式尚未开流 | HTTP 503，`error.code=UNKNOWN_BACKEND_ACTIVITY` |
| 已开流且连接仍可写 | HTTP 状态仍为 200。Chat 的事件包含 `error.code=UNKNOWN_BACKEND_ACTIVITY`，Responses 的事件包含 `type=error` 和 `code=UNKNOWN_BACKEND_ACTIVITY` |

超时错误可带 `timeout_phase`，值为 `connect`、`first_output`、`idle` 或 `total`。Chat 从 `error` 对象读取，Responses 开流后从错误事件顶层读取。建连失败且明确未派发时，按[重试规则](#同步推理的-429-和-503)处理。

结果未确认或未收到结束标记就断流时，请保留请求号和时间，先[核对收据](#用量与收据)。同步请求没有幂等去重，自动重发可能重复执行。

<a name="1-接入信息"></a>

## 接入信息

<a name="11-base-url"></a>

### Base URL

首次调用前，从管理员取得业务入口根地址和已授权的推理凭据。下文统一用 `MAAS_BASE_URL` 和 `MAAS_API_KEY` 表示这两个环境变量。根地址不含路径，末尾不带斜线。受控同机容器的业务入口见[部署说明](../../deploy/maas/NEW-PC-ROLLOUT.md#方案-c-固定-http-消费者入口)。其他网络使用管理员交付的地址，HTTPS 需验证证书。

先查询当前凭据可见的模型名。该请求不发起推理。

```bash
curl -sS -H "Authorization: Bearer ${MAAS_API_KEY}" "${MAAS_BASE_URL}/maas/v1/models"
```

| 客户端 | 地址填写方式 |
|---|---|
| HTTP / curl | 根地址拼接完整路径，例如 `${MAAS_BASE_URL}/maas/v1/responses` |
| OpenAI SDK | `base_url` 填 `${MAAS_BASE_URL}/maas/v1`，然后调用 `client.responses.create(...)` |

<a name="12-鉴权与项目"></a>

### 鉴权与项目

所有客户请求使用同一个认证头。

```http
Authorization: Bearer <MAAS_API_KEY>
```

推理凭据决定项目和可访问的模型。服务端按项目隔离任务、文件、幂等键和收据。同项目不同凭据共享额度，可按 ID 访问同项目资源。跨项目查询通常返回 404。请求头 `X-Project` 和 `X-User-ID` 不能改变项目归属。

由接入方的服务端保管凭据，避免写入前端、源码、日志或截图。最终用户鉴权、套餐和扣费由接入方管理。开通权限和调整额度请联系管理员。见[接入约定](../framework/SERVICE-ACCESS-POLICY.md)。

<a name="13-通用约定"></a>

### 通用约定

- JSON 请求使用 `Content-Type: application/json`。上传文件直接发送原始字节。
- 路径和模型名区分大小写。只有任务详情支持 `usage_type` 与 `include_result`。用量列表支持[筛选和分页](#用量列表分页与对账)，两个单条收据接口均不接受查询参数。
- 请分别保存调用方发出的**请求头** `X-Request-ID`（可选，用于[查询同步用量](#按请求号查询同步用量)）和 MaaS 独立生成的**响应头** `X-Request-ID`（用于排障）。禁止在请求号中写入凭据、用户信息或订单明文。异步 [`/maas/v1/ocr`](CONSUMER-OCR.md#当前异步接口) 在缺少 `Idempotency-Key` 时可能将该请求头的值保存为任务幂等键。
- 任务和收据的时间使用带时区的 ISO 8601 字符串。示例中的标识、用量与耗时仅用于展示格式。
- 代理错误可能返回 HTML。先检查 HTTP 状态和 `Content-Type`，再解析响应体。

<a name="2-接口列表"></a>

## 接口列表

公共操作包括[文件上传与下载](#文件上传与下载)、[异步任务提交](#异步任务提交)、[任务查询与取消](#任务查询与取消)和[用量查询](#用量与收据)。将下表路径直接拼接到入口根地址。

| 方法 | 路径 | 成功状态 | 用途 |
|---|---|---:|---|
| POST | `/maas/v1/ocr` | 202/200 | [通用文字识别的快捷入口](CONSUMER-OCR.md#当前异步接口) |
| POST | `/maas/v1/chat/completions` | 200 | [多模态生成](MULTIMODAL.md#chat-completions)和[纯文本生成](TEXT.md#文本-chat)支持流式，[单图 OCR](CONSUMER-OCR.md#同步-chat)仅非流式。 |
| POST | `/maas/v1/responses` | 200 | [多模态生成](MULTIMODAL.md)或[纯文本生成](TEXT.md)，均支持流式。 |
| POST | `/maas/v1/artifacts` | 201 | 上传输入文件 |
| GET | `/maas/v1/artifacts/{ident}` | 200 | 下载同项目的有效输入或结果 |
| POST | `/maas/v1/tasks` | 202 / 200 | [通用文字识别](CONSUMER-OCR.md#标准任务)、[单图信息提取](EXTRACTION.md)、[文档解析](DOCUMENT.md) |
| GET | `/maas/v1/tasks/{ident}` | 200 | 查询已知任务 |
| POST | `/maas/v1/tasks/{ident}/cancel` | 200 | 取消或请求取消 |
| GET | `/maas/v1/models` | 200 | 列出凭据可见的公开模型（OpenAI 兼容） |
| GET | `/maas/v1/models/{model_id}` | 200 | [查询模型详情](#模型详情)，兼容 OpenAI SDK 的 `models.retrieve()` |
| GET | `/maas/v1/usages` | 200 | 按时间范围与游标分页查询最终用量收据 |
| GET | `/maas/v1/usages/{ident}` | 200 | 按计量 ID 查询单条最终用量收据 |
| GET | `/maas/v1/usage-requests/{request_id}` | 200 | [按调用方请求号查询同步计量状态及收据](#按请求号查询同步用量) |
| GET | `/maas/v1/tasks/{ident}/usage` | 200 | 按任务 ID 查询单条最终用量收据 |

OpenAI 客户端可将 `base_url` 设为 `<MaaS 入口>/maas/v1`，使用现有 Bearer 凭据调用 `client.models.list()`。返回的 `data[].id` 是对外模型名，可直接用于该模型支持的推理接口。列表按 ID 排序，无匹配模型时返回 `{"object":"list","data":[]}`。每项的 `object` 为 `model`，`created` 为 GPUStack 提供的 Unix 秒时间戳，`owned_by` 为上游报告的所有者。

### 模型详情

用列表中的模型 ID 或[已公开的兼容名](#按模型组接入)请求 `GET /maas/v1/models/{model_id}`。名称区分大小写，使用一个完整路径段，不传查询参数或请求体。

**详情返回 200 表示当前凭据可查看模型的调用方式，不保证下一次推理可用。** 查询不执行推理、不预留并发名额，也不产生用量。模型刚启动时，目录和执行额度分别更新，可能先查到详情，随后的同步请求却收到 `503 CAPACITY_UNAVAILABLE`。已有额度但名额被占满时，可能收到 `429 SYNC_CAPACITY`。无需在每次推理前轮询详情，请按[推理响应中的错误码](#同步推理的-429-和-503)处理。

```bash
curl -sS -H "Authorization: Bearer ${MAAS_API_KEY}" \
  "${MAAS_BASE_URL}/maas/v1/models/Qwen4-35B-A3B-Lite-EDL"
```

```python
import os
from openai import OpenAI

base = os.environ["MAAS_BASE_URL"].rstrip("/")
client = OpenAI(base_url=f"{base}/maas/v1", api_key=os.environ["MAAS_API_KEY"])
detail = client.models.retrieve("Qwen4-35B-A3B-Lite-EDL")
print(detail.id, detail.model_extra["endpoints"], detail.model_extra["limits"])
```

响应直接返回一个模型对象。例如查询 `qwen4-35b-a3b-ud-q4-k-xl` 时，`id` 为 `Qwen4-35B-A3B-Lite-EDL`。请将返回的 `id` 填入 MaaS 推理请求的 `model`。外部网关的模型名和限制可能不同，见[多模态接入说明](MULTIMODAL.md)。完整示例见 [Qwen4](../framework/examples/model-detail/qwen4.json) 和 [PP-OCRv4](../framework/examples/model-detail/pp-ocrv4.json)。

每次查询都会检查当前凭据的权限和模型可见性。`id`、`object`、`created`、`owned_by` 与同一状态下的列表项一致。下表中的调用能力来自当前发布版本的快照。单次请求调整采样参数不影响快照。模型部署更改上下文长度等固定参数时会使用新 ID。平台新增选项或调整限制时，原 ID 的快照随版本更新。`created` 表示路由创建时间，不能用它判断调用能力是否变化。

| 字段 | 读取方式 |
|---|---|
| `input`、`output_formats` | 支持的输入类型和输出格式。 |
| `limits` | 已确认的限制和默认值。`max_request_bytes` 限制完整 JSON 请求体，`max_total_image_bytes` 限制解码后图片的合计字节数。时间单位为秒。上下文长度 `context_window_tokens` 是输入与输出合计可用的 token 数。字段缺失时不能假设无限制。Qwen4 的详情省略 `limits.max_output_tokens`，仍可在请求中指定输出上限。引擎按[剩余上下文](MULTIMODAL.md#单次请求的输出预算)校验。 |
| `endpoints` | 每个键是可调用的完整 POST 路径。`mode` 表示同步或异步，`streaming` 表示是否允许 `stream=true`。`streaming_timeouts` 见[生成模型同步超时](#生成模型同步超时)。各入口的 `required` 与 `optional` 分别列出必填字段和可调选项。点号表示嵌套字段，例如 `text.format` 写成 `{"text":{"format":{"type":"json_object"}}}`。 |
| `exactly_one_of`、`at_most_one_of` | 在对应入口的必填条件之外，前者要求组内恰好传一个有效值，后者允许至多一个。 |
| `task_result` | 仅异步模型提供。用提交返回的任务 ID 替换 `path` 中的 `{ident}`，通过 GET 查询。成功时按 `result_pointer` 读取内联结果，未内联时按[文件下载流程](#文件上传与下载)处理。 |

模型未登记、上游目录尚未列出该模型或当前凭据不可见时，统一返回 `404 MODEL_NOT_FOUND`。非法路径或查询参数可能由入口直接返回 404 或 400。授权通过后若能力快照异常，返回 `503 MODEL_CATALOG_INVALID`，请联系管理员。应用返回错误时，用 `X-Request-ID` 排查，参见[查询错误处理](#查询异步任务与文件的-429-和-503)。

<a name="4-文件上传与下载"></a>

## 文件上传与下载

### POST /maas/v1/artifacts

上传时携带 `Authorization`，请求体直接发送文件字节。PNG 和 JPEG 分别使用 `image/png` 和 `image/jpeg`。已开通文档模型的项目上传 PDF 时使用 `application/pdf`。

```http
POST /maas/v1/artifacts
Authorization: Bearer <key>
Content-Type: image/png

<raw PNG bytes>
```

201响应：

```json
{
  "id": "art_0123456789abcdef0123456789abcdef",
  "size": 12345,
  "sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
}
```

- size为字节数，sha256为上传字节哈希；响应不包含公开URL或expires_at。
- 文件接口还接受 `text/plain`、`application/json` 和 `application/octet-stream`，单图 OCR 只接受 PNG/JPEG。
- 文件须非空且不超过输入限额；上传阶段不是完整图片/模型输入有效性证明，后续推理仍可能拒绝。
- 上传没有幂等保证；同文件重传可产生新ID并占用存储。上传成功不自动创建任务。

### GET /maas/v1/artifacts/{ident}

返回原始文件内容，而非包裹在JSON中的下载URL。响应Content-Type为已登记媒体类型；异步OCR结果为application/json。同时设置：

```http
Cache-Control: no-store
Content-Disposition: attachment
```

仅同project可读。不存在/无权限通常404；已删除或TTL过期410/RESULT_EXPIRED（输入和结果都使用此错误码）；文件暂不可读503/ARTIFACT_UNAVAILABLE，完整性异常503/ARTIFACT_CORRUPT。没有承诺匿名、Range或长期有效的公开下载链接。

<a name="5-异步任务提交"></a>

## 异步任务提交

### POST /maas/v1/tasks

额外必需请求头：

```http
Idempotency-Key: client-business-request-001
```

以下用 PP-OCRv4 演示公共字段。请先[上传图片](#post-maasv1artifacts)，再将示例中的 `artifact_id` 替换为上传返回的 `id`。

```json
{
  "model": "PP-OCRv4",
  "input": {"image": {"artifact_id": "art_0123456789abcdef0123456789abcdef"}},
  "parameters": {},
  "timeout_seconds": 300,
  "max_attempts": 1
}
```

| 字段 | 必需 | 说明 |
|---|---|---|
| model | 是 | 非空逻辑模型名，最长128字符 |
| input | 是 | 单图模型使用 `input.image`，在 `artifact_id`、`image_base64` 和 `image_url` 中选一种。Unlimited-OCR-2 使用 `input.document`，在 `artifact_id`、`document_base64` 和 `document_url` 中选一种。 |
| parameters | 否 | 默认 `{}`。分别见 [PP-OCRv4](CONSUMER-OCR.md#标准任务)、[OvisOCR3](EXTRACTION.md#请求参数)、[Unlimited-OCR-2](DOCUMENT.md#请求参数) |
| timeout_seconds | 否 | 1–3,600 秒，自受理起计时，包含排队、执行、重试与结果保存。PP-OCRv4 和 OvisOCR3 默认 120 秒，Unlimited-OCR-2 默认 900 秒。 |
| max_attempts | 否 | 适用于所有异步任务。每个任务默认最多尝试 2 次，可设为 1–3 次，包含首次尝试。 |

请求包络、模型输入和参数只接受声明的字段。内嵌文件支持严格的裸 Base64 或 data URL，解码后默认最多 10 MiB。URL 输入要求使用受限公开 HTTP(S) 地址。Unlimited-OCR-2 通过 `document_url` 下载的 PDF 最多 90 MiB，PNG/JPEG 默认最多 10 MiB。下载总时限为 10 秒，超时不创建任务。慢速源站的 PDF 可先上传再引用 `artifact_id`。示例中的 300 秒是任务总期限，单次模型执行仍受模型预算限制。[文档输入说明](DOCUMENT.md#请求参数)

内嵌图片示例（已部署，无须预先上传）：

```json
{
  "model": "PP-OCRv4",
  "input": {"image": {"image_base64": "data:image/png;base64,<完整图片base64>"}},
  "parameters": {},
  "timeout_seconds": 120,
  "max_attempts": 1
}
```

解码图片默认不超过10MiB及20MP；内部保存为artifact。幂等指纹使用原请求，重复提交不重复存图；不要将同次重试的输入来源或字段名换成其他形式。

新任务返回202；同project同幂等键且请求语义一致返回原任务200，两者都设置 `Location: /maas/v1/tasks/{id}`。响应中的 `status` 表示任务状态，`error` 为 `null` 或包含 `code` 和 `message` 的对象。兼容入口 `POST /maas/v1/ocr` 使用 `state` 与 `error_code`。

```json
{
  "id": "task_0123456789abcdef0123456789abcdef",
  "model": "ocr.default",
  "revision": "registered-ocr-revision",
  "status": "QUEUED",
  "attempts": 0,
  "result_artifact_id": null,
  "error": null,
  "deadline": "2026-10-21T11:05:00Z",
  "created_at": "2026-10-21T11:00:00Z",
  "updated_at": "2026-10-21T11:00:00Z"
}
```

202只表示持久接纳，不保证已经推理或最终成功。排队/存储超额、身份/输入错误会拒绝；维护暂停不一定拒绝异步提交，但会停止派发，排队仍消耗deadline。

### 幂等规则

- Idempotency-Key必需、1–128字符，作用域为project+key；不是body request_id或X-Request-ID。
- 同键、相同经schema归一化的请求返回原任务；同键不同内容409/IDEMPOTENCY_CONFLICT。建议始终保存并重发完全相同body。
- 新上传产生新artifact ID，属于不同请求内容；不能带新ID复用旧幂等键。
- 幂等复用返回当前任务状态，可能已经成功/失败/取消，不会重新推理。鉴权、模型目录、存储检查等前置条件仍可能拒绝请求，不能理解为无条件缓存命中。
- 提交响应丢失：用原键+原body重查；若已有task ID，优先直接GET。不要换键自动重做UNKNOWN相关失败。

<a name="6-任务查询与取消"></a>

## 任务查询与取消

### GET /maas/v1/tasks/{ident}

任务详情响应设置 `Cache-Control: no-store`。轮询时只用 `status` 判断任务是否结束。`SUCCEEDED`、`FAILED` 和 `CANCELLED` 为终态。`FAILED` 时，`error` 说明任务失败的原因。`RETRY_WAIT` 时，`error` 可能携带上次尝试的错误，任务仍会等待重试。

成功 OCR 的 `result` 是结果文件中的 `outputs`，完整文件可用 `result_artifact_id` 下载。如果结果文件过期或不可读，`status` 保持 `SUCCEEDED`，`result` 为 `null`，`error` 说明读取失败的原因。建议每 1–2 秒轮询一次，并设置总等待时间。当前查询采用 HTTP 轮询。

只查状态时可传 `?include_result=false`。服务端跳过结果文件的读取与校验，`result` 固定为 `null`，同时保留任务状态、任务错误、用量和 `result_artifact_id`。省略参数时默认返回内联结果。

`input_artifact` 和 `result_artifact` 是文件生命周期摘要，包含文件 `id`、`expires_at`、`deleted_at` 和 `status`。没有关联文件时，对应摘要为 `null`。`AVAILABLE` 表示未到期且未登记清理，`EXPIRED` 表示已到期、尚未登记清理，`DELETED` 表示已登记清理。关联元数据无法确认时为 `METADATA_UNAVAILABLE`，摘要中的 ID 和时间都为 `null`。这些状态只根据数据库元数据计算，即使 `include_result=false` 也会返回。文件是否可读、校验是否通过，以实际读取结果为准。

使用 `include_result=false` 轮询时，收到 `SUCCEEDED` 后根据 `result_artifact.status` 决定是否下载。文件在查询与下载之间仍可能过期，下载返回 `410/RESULT_EXPIRED` 时，任务仍然是成功终态。 [Python 轮询与下载示例](../handbooks/USER.md#python-轮询与下载示例)

| status | 含义 | 客户端处理 |
|---|---|---|
| QUEUED | 等待派发 | 等待，注意总deadline |
| RETRY_WAIT | 等待有限重试 | 等待，不另建重复任务 |
| RUNNING | 执行器已领取 | 继续查询 |
| CANCEL_REQUESTED | 已请求运行中取消 | 仍可能有后台GPU活动 |
| SUCCEEDED | 结果/成功事件已提交 | 停止轮询。使用已返回的 `result`，或检查 `result_artifact.status` 后下载 |
| FAILED | 失败终态 | 查看 error.code 和 error.message；不能一律重做 |
| CANCELLED | 取消终态 | 不代表任意历史远端活动均已确认结束 |

attempts为领取次数，不一定等于真实GPU执行次数；维护导致的未发送延后也可能影响观察值。普通HTTP GET成功200也可能表示所查任务已FAILED，应检查 status。

UNKNOWN不是任务查询的 status，而是内部远端活动状态；任务可能已FAILED，error.code 为 UNKNOWN_BACKEND_ACTIVITY，系统仍阻止新的推理。任务终态不是GPU已空闲证明。

### POST /maas/v1/tasks/{ident}/cancel

无需请求体。HTTP 200 返回与标准任务提交接口相同的 `status` 和 `error` 字段。QUEUED/RETRY_WAIT转CANCELLED，RUNNING转CANCEL_REQUESTED，已有终态保留。重复取消不会新建任务。任务不存在或跨project返回404。

取消不保证立即终止GPU；客户端中止请求/停止轮询也不会自动取消任务。没有删除任务或手工重试API。

<a name="9-限制保留与失败语义"></a>

## 限制、保留与失败语义

以下是默认限制。具体可用容量取决于授权、就绪实例数及运维设置。

| 项目 | 限制或行为 |
|---|---|
| 请求体 | Chat、Responses、`/maas/v1/ocr` 和 `/maas/v1/tasks` 的整个 JSON 请求体默认最多 20 MiB，包含 Base64 编码开销。任务使用 URL 或 `artifact_id` 时上限相同 |
| 图片 | 两款 Qwen4 的 Chat 和 Responses [每张最多 600 万像素](MULTIMODAL.md#限制与错误)，每次最多 60 张，解码后合计不超过 10 MiB。OCR 和文档解析的单张 PNG/JPEG 最多 2,000 万像素，文件默认最多 10 MiB |
| PDF | 无加密 PDF，1–10 页。文件上传或 `document_url` 下载最多 90 MiB，URL 下载总时限 10 秒。`document_base64` 解码后默认最多 10 MiB |
| 并发 | 见[生成模型的并发额度](RESPONSES.md#模型与额度)。同步额度满时可能返回 `429 SYNC_CAPACITY`。异步队列满时返回 `429 QUEUE_FULL`，排队时间计入任务总期限 |
| 输入及结果文件 | 默认分别从上传或创建时起保留 24 小时，过期下载返回 410。活动任务引用保护只影响清理，不延长客户下载期限 |
| 维护及断流 | 暂停接单时可能返回 503。单笔推理无法确认结束时记为 `UNKNOWN`，应先核对收据，避免重复提交 |

任务状态、结果文件和收据分别保存。即使任务为 `SUCCEEDED`，结果文件也可能已过期。请在有效期内下载。

<a name="10-错误格式与处理"></a>

## 错误格式与处理

业务错误包含错误码、说明、重试提示和请求标识。Responses 的服务错误通常另有 `error.type` 和 `error.param`。后者标明出错参数，无法定位时为 `null`。通用异常 `SERVICE_UNAVAILABLE` 可能省略这两个字段。

**`error.retryable` 表示服务端是否建议自动重试当前请求。** 为 `false` 时不要自动重发，故障仍可能恢复。为 `true` 时还要核对 HTTP 状态码、`error.code`、幂等要求和重试时限。下例中的 429 可以降低并发后退避重试。

```json
{
  "error": {
    "code": "SYNC_CAPACITY",
    "message": "Synchronous admission capacity reached",
    "retryable": true,
    "request_id": "req_example"
  }
}
```

| HTTP/代码 | 含义 |
|---|---|
| 400 IDEMPOTENCY_REQUIRED | 未提供有效异步幂等键 |
| 401 UNAUTHENTICATED | 缺少或未登记key |
| 403 AUTH_DENIED / AUTH_REVOKED / MODEL_FORBIDDEN | 上游拒绝、撤销或模型无权限 |
| 404 NOT_FOUND / INPUT_NOT_FOUND / MODEL_NOT_FOUND | 资源/有效输入/模型不存在或不可访问 |
| 409 IDEMPOTENCY_CONFLICT | 异步提交时，同一幂等键对应的请求内容不同 |
| 409 MODEL_REVISION_CHANGED | 模型配置发生变化。Chat 和 Responses 在参数校验后、派发前检查配置，异步任务也可能在准备图片时发现变化 |
| 410 RESULT_EXPIRED | 输入/结果已到期或删除 |
| 413 INPUT_SIZE / REQUEST_SIZE / IMAGE_PIXELS | 上传、JSON、解码字节或兼容OCR像素超限 |
| 415 MEDIA_TYPE / IMAGE_FORMAT | 上传媒体类型不允许或图片格式不支持 |
| 415 UPSTREAM_REJECTED | Chat 或 Responses 的推理上游返回 415，MaaS 保留该状态码并返回统一错误体 |
| 422 INPUT_INVALID / SYNC_INPUT / SYNC_UNSUPPORTED | schema错误、同步格式或模型不支持 |
| 422 IMAGE_BASE64 / IMAGE_INVALID | 兼容OCR的base64或PNG/JPEG内容无效 |
| 422 IMAGE_URL_NOT_ALLOWED / IMAGE_URL_REDIRECT / IMAGE_FETCH_FAILED / IMAGE_ENCODING | 图片URL受限、重定向、下载失败或HTTP压缩不支持 |
| 408 IMAGE_FETCH_TIMEOUT | 兼容OCR输入准备超时，未发送推理 |
| 429 / 503 | 见[同步推理](#同步推理的-429-和-503)和[查询、异步任务与文件](#查询异步任务与文件的-429-和-503)的处理规则 |
| 502 OUTPUT_INVALID / OUTPUT_SIZE / OUTPUT_ENCODING | 同步上游响应格式/大小/编码异常 |

表中列出常见错误。同步 `UPSTREAM_REJECTED` 可能保留部分上游 4xx 状态码。异步任务查询即使返回 HTTP 200，也要按任务的 [`status`](#任务查询与取消) 判断执行结果。

### 同步推理的 429 和 503

Chat 和 Responses 没有幂等去重，重发可能重复执行并产生多笔用量。建议关闭 SDK 按状态码自动重试的功能（OpenAI Python SDK 设置 `max_retries=0`）。

**可自动重试的情况**　非流式或开流前收到 MaaS 的 JSON 错误时，先检查 `error.retryable`。只有它为 `true`，且 HTTP 状态和 `error.code` 匹配下表中的同一行，才可自动重试。下列情况均未向推理后端发送请求。

| HTTP | `error.code` | 发生了什么 | 客户端处理 |
|---|---|---|---|
| 429 | `SYNC_CAPACITY` | 同步请求的并发名额已满 | 降低并发，退避重试 |
| 429 | `SYNC_CONTROLLER_CAPACITY` | MaaS 同步入口已满 | 降低并发，退避重试 |
| 503 | `CAPACITY_UNAVAILABLE` | 当前没有有效执行额度，例如模型刚启动，额度尚未更新 | 退避重试，持续失败时联系管理员 |
| 503 | `AUTH_UNAVAILABLE` | 鉴权服务暂不可用 | 退避重试 |
| 503 | `UPSTREAM_CONNECT_FAILED` | MaaS 未能与 GPUStack 建立连接，确定未发出推理请求 | 退避重试 |

**退避示例**　首次失败后，在业务总时限内最多重试 3 次，依次等待 1、2、4 秒，每次再加少量随机延迟，避免多个客户端同时重试。若收到 `Retry-After`，至少等到指定时间。服务不保证返回该响应头。每次失败都重新判断，超过时限或不再满足条件就停止。

**其他情况不要自动重发**　常见的 503 按下表处理。

| HTTP | `error.code` | 发生了什么 | 客户端处理 |
|---|---|---|---|
| 503 | `MAINTENANCE_PAUSED` | 维护期间暂停派发 | 停止自动重试，等待维护结束 |
| 503 | `BACKEND_QUARANTINED` | 先前的推理是否结束尚未确认，相关请求暂停派发 | 等待恢复，持续异常时联系管理员 |
| 503 | `BINDING_INVALID` / `MODEL_CATALOG_INVALID` | 凭据绑定或模型目录配置异常 | 联系管理员修复配置 |
| 503 | `EXECUTION_NOT_STARTED` | 请求在推理开始前已关闭 | 保留请求 ID，联系管理员排查 |
| 503 | `UNKNOWN_BACKEND_ACTIVITY` | 推理可能已经执行，结果无法确认 | 禁止自动重发，先核对收据 |
| 503 | `SERVICE_UNAVAILABLE` | 内部异常可能发生在派发前，也可能发生在推理成功后保存结果时 | `retryable=false`，禁止自动重发，先核对收据 |

**兼容旧版服务**　旧版可能对 `SERVICE_UNAVAILABLE` 返回 `retryable=true`。此时仍按错误码停止自动重试，以免重复执行和计量。

**结果不明时**　请求发出后超时、断流、收到代理错误页或未识别的错误，都不要自动重发或切换协议重发。[已开流的错误](#生成模型同步超时)可能仍是 HTTP 200。保留请求号、模型名和时间，先[核对收据](#用量与收据)，必要时联系管理员。未查到收据也不能证明请求未执行。

### 查询、异步任务与文件的 429 和 503

| 操作与错误 | 客户端处理 |
|---|---|
| 查询、异步提交或文件操作返回 503 `SERVICE_UNAVAILABLE` | `retryable=false`，停止自动重发，保留请求 ID。提交结果不明时按下方规则确认是否已受理 |
| 模型列表或详情返回 503 `AUTH_UNAVAILABLE` / `MODELS_UNAVAILABLE` | 鉴权或上游目录暂不可用，可退避重试原 GET。遇到 `BINDING_INVALID` / `MODEL_CATALOG_INVALID` 请联系管理员 |
| 异步提交返回 429 `QUEUE_FULL` / `IMAGE_FETCH_CAPACITY` / `DOCUMENT_PREPROCESS_CAPACITY` | 队列已满或输入处理繁忙，降低提交速度，退避后用原幂等键和原请求体重试 |
| 异步提交返回 503 `AUTH_UNAVAILABLE` / `CAPACITY_UNAVAILABLE` | 鉴权或队列容量检查暂不可用，退避后用原幂等键和原请求体重试 |
| 异步提交返回 503 `MODEL_SUBMISSIONS_CLOSED` | 暂停接收新任务，等待恢复。已有任务继续按 ID 查询 |
| 文件或任务请求返回 429 `STORAGE_QUOTA` / 503 `STORAGE_FULL` | 等待配额或存储空间释放，必要时联系管理员 |
| 下载返回 503 `ARTIFACT_UNAVAILABLE` / `ARTIFACT_CORRUPT` | 文件暂不可读时可退避重试原 GET。完整性校验失败时联系管理员，无需重新提交推理 |

**异步提交结果不明时**　已有任务 ID 就[查询原任务](#任务查询与取消)。`QUEUED` 表示已受理，可能仍在等执行额度。没有任务 ID 时，仅使用[原幂等键和原请求体](#幂等规则)确认是否受理，不要换键重发。`/maas/v1/ocr` 首次提交时若未提供可复用的键或请求标识，不要自动重发。

<a name="11-用量与收据"></a>

## 用量与收据

每次适用计量的成功执行生成一张最终收据。维护探针不计量。MaaS 提供使用量，扣费由接入方处理。

| 已有信息 | 查询接口 |
|---|---|
| 非流式成功响应头 `X-Usage-ID` | `GET /maas/v1/usages/{ident}` |
| 同步推理时发出的 `X-Request-ID` | [`GET /maas/v1/usage-requests/{request_id}`](#按请求号查询同步用量)，含流式 |
| 异步任务 ID | `GET /maas/v1/tasks/{ident}/usage` |
| 无请求号且丢失收据 ID，或批量对账 | `GET /maas/v1/usages`，按入账时间、模型及来源筛选 |

token 是模型处理文本和图片的计量单位。三款 Qwen 模型的 Chat 与 Responses 都使用 `TextChatUsage` 收据，只记录输入和输出 token。按模型查询时，结果包含该模型两种协议的收据。两款 Qwen4 的图片用量计入输入 token。

**历史收据**　单笔和列表查询都按[当前对外 ID](#qwen-模型-id)展示 Qwen 的 `model`。改名后重新查询同一笔收据，`model` 可能变化，收据 `id`、执行版本 `revision` 和用量保持不变。请按收据 `id` 去重。

- 新生成的异步 OCR 结果通过 `metering` 提供用量收据。历史文件可能仍含固定任务计数 `usage`。也可直接调用 `GET /maas/v1/tasks/{ident}/usage` 查询收据。
- 同步单图 OCR 成功时响应头 `X-Usage-ID` 可用于 `GET /maas/v1/usages/{计量ID}` 查询；原 OCR/Chat 响应体不变。
- `successful_images`（单图）与 `successful_pages`（文档）为成功数量，`tokens` 只反映真实上游报告；未上报或无效时 `input_tokens` / `output_tokens` 为 `null` 且 `tokens.status=unavailable`，不代表 0 或免费。
- 结果文件过期不清理收据；账本表当前无自动 TTL。历史旧任务不补账，没有最终收据时返回 `404/USAGE_NOT_AVAILABLE`（`/tasks/{ident}/usage` 任务本身不存在时返回 `404/NOT_FOUND`）。跨 project 不可见。

**流式 Chat 的用量分片与收据可能不同。** 设置 `stream_options.include_usage=true` 时，MaaS 在 `[DONE]` 前透传上游最后一个独立用量分片（如有）。只有 `choices=[]` 且含 `usage` 键的分片才算独立报告，`usage: null` 也计一次。收据只采信生成结束后、`[DONE]` 前的唯一独立报告。提前、重复或流内非空字符串响应 ID 冲突时，收据标记 `tokens.status=unavailable` 和 `UPSTREAM_USAGE_INVALID`。即使收到了计数，对账也以收据为准。

### 按请求号查询同步用量

本节适用于已启用请求号关联和查询的 MaaS 入口。需要在断流、超时或丢失响应头后核对某次推理时，请在发送前生成并保存随机请求号。Chat、Responses 和同步单图 OCR 均支持。**不传号仍正常推理和计量。** 异步提交不建立用量关联，请按任务 ID 查收据。

下面的第一条 `curl` 会发起一次真实推理。第二条只查询该号的计量状态。使用 OpenAI Python SDK 时，先用 `client.with_options(max_retries=0)` 关闭客户端自动重试，再在推理方法的 `create(...)` 中传入 `extra_headers={"X-Request-ID": request_id}`。

```bash
request_id=$(python3 -c 'import uuid; print(uuid.uuid4().hex)')
curl -sS -N -H "Authorization: Bearer ${MAAS_API_KEY}" \
  -H "Content-Type: application/json" -H "X-Request-ID: ${request_id}" \
  -d '{"model":"Qwen3.5-9B-FP8-POA","messages":[{"role":"user","content":"只回答 OK"}],"stream":true}' \
  "${MAAS_BASE_URL}/maas/v1/chat/completions"
curl -sS -H "Authorization: Bearer ${MAAS_API_KEY}" \
  "${MAAS_BASE_URL}/maas/v1/usage-requests/${request_id}"
```

- **请求头**　只关联一个 `X-Request-ID`。去掉首尾空格和水平制表符后，须完整匹配 `[A-Za-z0-9][A-Za-z0-9._-]{0,127}`，区分大小写。空值、同名多头、逗号合并值或格式不符只跳过关联。请确认代理原样转发。同步接口不使用 `X-Client-Request-Id`、`Idempotency-Key` 或正文 `request_id` 代替。
- **安全**　边缘错误日志和外部代理可能记录完整查询路径。只用无业务含义的随机号，在调用方保存订单映射。若曾误传敏感信息，请勿用该值查询。
- **同号多笔**　同一项目可用其他有效凭据查询。同步调用不按请求号或幂等键去重。每次受理独立返回一项，请勿给所有请求填固定值，否则定位最新调用可能需要翻过大量历史记录。

HTTP 200 返回 `items`、`has_more` 和 `next_cursor`。每项的 `source_type` 固定为 `sync`。`created_at` 是建立关联的 UTC 时间，只用于辅助核查。`model` 沿用收据的模型名，来源缺失时为 `null`。见 [OpenAPI](OPENAPI.md#用量查询) 的同号多笔示例。

| `status` | `usage` | 处理方式 |
|---|---|---|
| `pending` | `null` | 已受理，稍后重查 |
| `final` | 完整收据 | 已提交，按 `usage.id` 去重。若 `tokens.status=unavailable`，先挂起按 token 计价的账目 |
| `no_usage` | `null` | 已确认不出收据，如明确拒绝、未启动或按兼容规则免计量的 OCR 透传 |
| `unknown` | `null` | 执行结果或计量依据无法确认。保留记录待核查，不能视为零用量或自动重发 |

只支持 `limit`（1–500，默认 100）和 `cursor`。按关联行号升序返回，将 `next_cursor` 原样传给同项目同号的下次查询。有效游标后无记录返回 200 空列表，末页为 `has_more=false`、`next_cursor=null`。较早受理的记录可能晚提交，状态也会更新。刷新请从首页重查，批量对账用下方的用量列表。

**首页 `404 NOT_FOUND` 不能证明未执行。** 还在等待受理、未收到有效号、启用关联前的调用或跨项目查询均可能查无记录。入口可直接拒绝非规范路径或错误方法（404）、未知参数（400）。应用校验到请求号格式不符、非法或重复参数、错用游标时返回 `422 INPUT_INVALID`。查询成功和失败均设置 `Cache-Control: no-store`。

### 用量列表分页与对账

`GET /maas/v1/usages` 按账本行的 `created_at` 和计量 ID 升序（`created_at ASC, id ASC`）返回当前项目的最终收据，可按时段核对项目用量，也可在同步响应丢失 `X-Usage-ID` 后补查。

**时间窗口按账本行的创建时间筛选。** 收据的 `recorded_at` 是应用构造收据的时间，两者可能跨日。请按收据 `id` 去重保存，再按约定账期归集。不要用 `recorded_at` 再次过滤已拉到的收据或自行构造游标。

并发写入时，较早创建的记录可能在翻页后才提交。定时对账应重叠查询相邻时段并按收据 `id` 去重。单次遍历不能保证读到所有迟提交的收据。

- `start_time` / `end_time`：带时区偏移的 ISO-8601 时间（半开区间 `[start_time, end_time)`，`created_at >= start_time` 且 `created_at < end_time`）。
- `source_type`：可选 `task` 或 `sync`。
- `model`：可选模型过滤，支持对外模型名（如 `PP-OCRv4`、`OvisOCR3`、`Unlimited-OCR-2`）和规范逻辑名。
- `limit`：每页条数 `1..500`，默认 `100`。
- `cursor`：上一页返回的 `next_cursor`（与原过滤条件绑定，翻页须保持原过滤参数不变）。

```bash
curl -H "Authorization: Bearer ${MAAS_API_KEY}" \
  "${MAAS_BASE_URL}/maas/v1/usages?start_time=2026-12-08T00:00:00Z&end_time=2026-12-09T00:00:00Z&limit=100"
```

### 按计量类型查询（仅任务详情）

仅任务详情 `GET /maas/v1/tasks/{ident}` 支持 `usage_type` 可选参数（`images` / `pages` / `tokens`）。其他用量查询均不接受 `usage_type`，单条收据查询不接受查询参数。

| 查询参数 | HTTP 200 `usage` 示例 |
| --- | --- |
| `usage_type=images` | `{"successful_images":1}` |
| `usage_type=pages` | `{"successful_pages":2}` |
| `usage_type=tokens` | `{"input_tokens":11,"output_tokens":22}` |

任务详情 `GET /maas/v1/tasks/{ident}` 省略 `usage_type` 时同样返回完整最终收据（单图模型为 `OCRUsage`，文档模型为 `DocumentUsage`，同时包含成功计数、真实 `tokens` 状态/数值与去重 `id`）；传入 `usage_type` 时只筛选嵌套的 `usage` 字段，任务状态和识别结果仍随详情返回。任务没有最终收据时，详情中的 `usage` 为 `null`。模型未报告有效 token 时指定 `usage_type=tokens` 返回 HTTP 422 和 `USAGE_TYPE_UNSUPPORTED`。

```bash
curl -H "Authorization: Bearer ${MAAS_API_KEY}" "${MAAS_BASE_URL}/maas/v1/tasks/task_example?usage_type=images"
curl -H "Authorization: Bearer ${MAAS_API_KEY}" "${MAAS_BASE_URL}/maas/v1/tasks/task_example?usage_type=tokens"
```

第一条请求的 `usage` 示例为 `{"successful_images":1}`。第二条在上游提供有效 token 用量时，`usage` 示例为 `{"input_tokens":11,"output_tokens":22}`。请用实际任务 ID 替换 `task_example`。

<a name="12-相关文档"></a>

## 相关文档

[调用方手册](../handbooks/USER.md) · [端到端验收](../../e2e/README.md) · [运维派发上限](DISPATCH-LIMITS.md) · [副本调节](../framework/REPLICA-CONTROL-API.md)

客户推理凭据仅用于业务接口。运维接口使用独立授权。
