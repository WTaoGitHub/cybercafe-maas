# MaaS 客户 API 手册

2026-12-15 · [Responses 接入指南](RESPONSES.md) · [OpenAPI 使用说明](OPENAPI.md) · [YAML](openapi.yaml) · [JSON](openapi.json)

| 我想做什么 | 从这里开始 |
|---|---|
| 调用 Qwen 文本生成、多图理解、结构化输出 | [Responses 快速开始](RESPONSES.md#快速开始) |
| 沿用 Chat 消息和流式格式 | [9B 文本 Chat](#33-同步文本-chat) |
| 识别单张图片 | [同步 Chat OCR](#32-同步-chat-入口) 或 [异步 OCR 快捷入口](CONSUMER-OCR.md#当前异步接口) |
| 提取单图字段、解析 PDF 或查询任务 | [异步任务提交](#5-异步任务提交) · [模型选择](#7-模型列表与请求格式) · [查询与取消](#6-任务查询与取消) |
| 核对 token 和成功用量 | [收据查询](#11-用量与收据) · [分页对账](#用量列表分页与对账) |
| 排查拒绝、超时或断流 | [限制与保留](#9-限制保留与失败语义) · [错误处理](#10-错误格式与处理) |

## 1. 接入信息

### 1.1 Base URL

从管理员取得业务入口根地址和已授权的推理凭据。下文统一用 `MAAS_BASE_URL` 和 `MAAS_API_KEY` 表示这两个环境变量。根地址不含路径，末尾不带斜线。受控同机容器的业务入口见[部署说明](../../deploy/maas/NEW-PC-ROLLOUT.md#方案-c-固定-http-消费者入口)。其他网络使用管理员交付的地址，HTTPS 需验证证书。

先查询可用的模型名。该请求不发起推理。

```bash
curl -sS -H "Authorization: Bearer ${MAAS_API_KEY}" "${MAAS_BASE_URL}/maas/v1/models"
```

| 客户端 | 地址填写方式 |
|---|---|
| HTTP / curl | 根地址拼接完整路径，例如 `${MAAS_BASE_URL}/maas/v1/responses` |
| OpenAI SDK | `base_url` 填 `${MAAS_BASE_URL}/maas/v1`，然后调用 `client.responses.create(...)` |

### 1.2 鉴权与项目

所有客户请求使用同一个认证头。

```http
Authorization: Bearer <MAAS_API_KEY>
```

推理凭据决定项目和可访问的模型。服务端按项目隔离任务、文件、幂等键和收据。同项目不同凭据共享额度，可按 ID 访问同项目资源。跨项目查询通常返回 404。请求头 `X-Project` 和 `X-User-ID` 不能改变项目归属。

由接入方的服务端保管凭据，避免写入前端、源码、日志或截图。最终用户鉴权、套餐和扣费由接入方管理。开通权限和调整额度请联系管理员。见[接入约定](../framework/SERVICE-ACCESS-POLICY.md)。

### 1.3 通用约定

- JSON 请求使用 `Content-Type: application/json`。上传文件直接发送原始字节。
- 路径和模型名区分大小写。只有任务详情支持 `usage_type` 与 `include_result`。用量列表支持[筛选和分页](#用量列表分页与对账)，两个单条收据接口均不接受查询参数。
- 排查问题时保留响应头 `X-Request-ID`。同步推理不支持幂等重放。异步 `/maas/v1/ocr` 在缺少 `Idempotency-Key` 时可用请求头 `X-Request-ID` 作为备用幂等键。
- 任务和收据的时间使用带时区的 ISO 8601 字符串。示例中的标识、用量与耗时仅用于展示格式。
- 代理错误可能返回 HTML。先检查 HTTP 状态和 `Content-Type`，再解析响应体。

## 2. 接口列表

将下表路径直接拼接到入口根地址。

| 方法 | 路径 | 成功状态 | 用途 |
|---|---|---:|---|
| POST | `/maas/v1/ocr` | 202/200 | [异步 OCR 任务提交](CONSUMER-OCR.md) |
| POST | `/maas/v1/chat/completions` | 200 | 同步文本 Chat 或单图 OCR。文本 Chat 支持 SSE。 |
| POST | `/maas/v1/responses` | 200 | 文本、Qwen4 多图及 JSON Schema 输出，支持流式返回。 |
| POST | `/maas/v1/artifacts` | 201 | 上传输入文件 |
| GET | `/maas/v1/artifacts/{ident}` | 200 | 下载同项目的有效输入或结果 |
| POST | `/maas/v1/tasks` | 202 / 200 | 新建异步任务 / 幂等复用 |
| GET | `/maas/v1/tasks/{ident}` | 200 | 查询已知任务 |
| POST | `/maas/v1/tasks/{ident}/cancel` | 200 | 取消或请求取消 |
| GET | `/maas/v1/models` | 200 | OpenAI 兼容的已授权模型列表 |
| GET | `/maas/v1/usages` | 200 | 按时间范围与游标分页查询最终用量收据 |
| GET | `/maas/v1/usages/{ident}` | 200 | 按计量 ID 查询单条最终用量收据 |
| GET | `/maas/v1/tasks/{ident}/usage` | 200 | 按任务 ID 查询单条最终用量收据 |

OpenAI 客户端可将 `base_url` 设为 `<MaaS 入口>/maas/v1`，使用现有 Bearer 凭据调用 `client.models.list()`。返回的 `data[].id` 是对外模型名，可直接用于该模型支持的推理接口。列表按 ID 排序，无匹配模型时返回 `{"object":"list","data":[]}`。每项的 `object` 为 `model`，`created` 为 GPUStack 提供的 Unix 秒时间戳，`owned_by` 为上游报告的所有者。

各模型的接口、输入格式和兼容名称见[模型列表](#7-模型列表与请求格式)。

## 3. 同步推理与 OCR

### 3.1 异步 OCR 快捷入口

`POST /maas/v1/ocr` 直接接收单张图片并返回任务。详见[消费者 OCR 契约](CONSUMER-OCR.md)。

### 3.2 同步 Chat 入口

通过 `POST /maas/v1/chat/completions` 发起同步 Chat OCR 请求，使用已登记的 Bearer 凭据。

请求体：

```json
{
  "model": "ocr.default",
  "stream": false,
  "messages": [
    {"role": "user", "content": [
      {"type": "image_url", "image_url": {"url": "data:image/png;base64,<BASE64_IMAGE>"}}
    ]}
  ]
}
```

| 字段 | 要求 |
|---|---|
| model | 必填，已授权的逻辑模型名 |
| stream | 省略视为false；只能false，不支持SSE |
| messages | 使用上例单张PNG/JPEG的base64 data URL结构 |

JPEG使用 `data:image/jpeg;base64,...`。`image_url.url`此处不支持远程HTTP图片地址。顶层image_base64、image_url、language、return_boxes不属于本节Chat契约；需要这些字段请使用[异步 OCR 快捷入口](CONSUMER-OCR.md)。prompt仍不属于OCR契约；后端忽略字段不代表支持其语义。

成功返回Chat completion envelope：

```json
{
  "id": "ocr-example",
  "object": "chat.completion",
  "created": 1792557600,
  "model": "<upstream-route-name>",
  "choices": [
    {"index": 0, "message": {"role": "assistant", "content": "{\"text\":\"示例文字\",\"lines\":[{\"box\":[[0,0],[100,0],[100,20],[0,20]],\"text\":\"示例文字\",\"score\":0.98}],\"elapsed_ms\":120.0,\"node\":\"GPU-node-identifier\"}"}, "finish_reason": "stop"}
  ]
}
```

`choices[0].message.content`是**JSON字符串**，需要第二次JSON解析，内容格式见第8节。网关可能重写响应model为上游路由名，不应依赖它回显ocr.default。OCR没有真实token用量，响应不承诺提供token usage。

同步请求等待OCR完成，无持久task ID、结果下载ID或同步幂等保证。超时/断连时后台可能已经执行，不能自动重发来“确认”。同步执行上限为登记的模型预算与 120 秒中的较小值。若模型当前仅剩1个有效并发槽位，同步请求会在执行预算外先等待下一个空位（默认最多3秒），超时仍未获得槽位时返回可重试 `429 SYNC_CAPACITY`。

### 3.3 同步文本 Chat

通过 `POST /maas/v1/chat/completions` 发送文本，使用获准访问该模型的 Bearer Key。

```json
{
  "model": "qwen3.5-9b-fp8",
  "messages": [{"role": "user", "content": "用一句话解释什么是显存。"}],
  "max_tokens": 64,
  "stream": false
}
```

- `messages` 支持 `system`、`user`、`assistant` 角色，至少有一条 `user` 消息。内容可用字符串或 `{"type":"text","text":"..."}` 组成的数组。
- `max_tokens` 或 `max_completion_tokens` 二选一。MaaS 接口接受 1–2048，默认 512。现役 9B 的总上下文为 2,048 token，展开聊天模板后的输入 token 与请求的输出上限之和须在此范围内。支持 `temperature`、`top_p` 和 `chat_template_kwargs.enable_thinking`，思考模式默认关闭。
- `qwen3.5-9b-fp8` 的流式和非流式文本请求均可传 `min_tokens`，取 0–2048 的整数，且须小于等于有效输出上限。例如，`"min_tokens": 180, "max_tokens": 256` 让引擎至少生成 180 个 token 后才允许自然结束。省略或传 0 时允许随时自然结束。思考 token 也计入生成长度。超时或断流可中断响应。字段类型或取值不符合要求时返回 `422 SYNC_INPUT`。
- 从 `choices[0].message.content` 读取回复。`usage` 返回上游原始 token 用量，`X-Usage-ID` 对应 MaaS 的最终收据，可通过 `/maas/v1/usages/{ident}` 获取。收据的 `tokens.status` 表示用量是否有有效上游报告。
- 按当前部署配置，`qwen3.5-9b-fp8` 每个就绪副本最多同时处理 20 笔同步请求，额度满时返回 `429 SYNC_CAPACITY`。发送后结果不明时返回 `503 UNKNOWN_BACKEND_ACTIVITY`，同步端点没有请求去重。

#### 流式响应

给纯文本请求设置 `"stream": true`。响应类型是 `text/event-stream`。客户端按 SSE 记录读取 `choices[0].delta.content`，并以 `data: [DONE]` 确认正常结束。传 `"stream_options":{"include_usage":true}` 时，完成标记前会返回一条 `choices: []` 的上游 token 用量分片。

MaaS 在收到上游结束标记后写入一笔最终用量收据，然后发送 `[DONE]`。流式响应头发出时收据尚未生成，用量核对可用 `GET /maas/v1/usages?source_type=sync&model=qwen3.5-9b-fp8` 配合时间范围。若结束标记前连接断开，MaaS 将未确认的尝试记录为 `UNKNOWN`。若连接仍可用，流中会返回 `error` 记录。出现断流后再次发送属于新请求。

### 3.4 Responses

`POST /maas/v1/responses` 支持无状态生成，三款模型均默认关闭思考。9B 仅支持文本，与 Chat 共用每个就绪实例的 20 路并发。两款 Qwen4 各自每个就绪实例支持 2 路并发，可传多图和 JSON Schema。详见 [Responses 接入指南](RESPONSES.md)。

| 协议 | 请求字段 | 非流式正文 | 流式正文 | 流式成功标记 |
|---|---|---|---|---|
| Responses | `input`、`max_output_tokens` | SDK 的 `output_text`，或读取 `output` 中的消息 | `response.output_text.delta` 事件的 `delta` | `response.completed` |
| 文本 Chat | `messages`、`max_tokens` 或 `max_completion_tokens` | `choices[0].message.content` | `choices[0].delta.content` | `[DONE]` |

两种协议的非流式成功响应都可通过 `X-Usage-ID` 查收据。流式请求用[用量列表](#用量列表分页与对账)核对。

## 4. 文件上传与下载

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

## 5. 异步任务提交

### POST /maas/v1/tasks

额外必需请求头：

```http
Idempotency-Key: client-business-request-001
```

请求体：

```json
{
  "model": "ocr.default",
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
| parameters | 否 | 默认 `{}`。PP-OCRv4 支持 `return_boxes`，默认 `true` |
| timeout_seconds | 否 | 1–3,600 秒，自受理起计时，包含排队、执行、重试与结果保存。PP-OCRv4 和 OvisOCR3 默认 120 秒，Unlimited-OCR-2 默认 900 秒。 |
| max_attempts | 否 | 适用于所有异步任务。每个任务默认最多尝试 2 次，可设为 1–3 次，包含首次尝试。 |

请求包络、模型输入和参数只接受声明的字段。内嵌文件支持严格的裸 Base64 或 data URL，解码后默认最多 10 MiB。URL 输入要求使用受限公开 HTTP(S) 地址。Unlimited-OCR-2 通过 `document_url` 下载的 PDF 最多 90 MiB，PNG/JPEG 默认最多 10 MiB。下载总时限为 10 秒，超时不创建任务。慢速源站的 PDF 可先上传再引用 `artifact_id`。示例中的 300 秒是任务总期限，单次模型执行仍受模型预算限制。[文档输入说明](../../deploy/maas/DOCUMENT-OCR.md)

内嵌图片示例（已部署，无须预先上传）：

```json
{
  "model": "ocr.default",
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

## 6. 任务查询与取消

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

## 7. 模型列表与请求格式

`GET /maas/v1/models` 返回已授权且上游可见的模型。列出模型不保证此刻有空闲并发名额。

| 模型 | 兼容名称 | 请求方式 | 输入与结果 |
|---|---|---|---|
| `qwen3.5-9b-fp8` | — | Responses 或文本 Chat | 纯文本，支持流式和非流式 |
| `qwen4-35b-a3b-ud-q4-k-xl`、`qwen4-35b-a3b-ud-iq4-xs` | — | Responses | 文本、内嵌 JPEG/PNG，多图与 JSON Schema 可组合 |
| `PP-OCRv4` | `ocr.default` | Chat、`/maas/v1/ocr` 或 `/maas/v1/tasks` | 单张图片，文字和行级信息 |
| `OvisOCR3` | `ocr.ovisocr3` | `/maas/v1/tasks` | 单张图片和可选提示词，返回文本或 JSON 字符串 |
| `Unlimited-OCR-2` | `document.unlimited-ocr-2` | `/maas/v1/tasks` | `input.document` 提交 PDF、PNG 或 JPEG，返回版面与 Markdown。见[文档输入说明](../../deploy/maas/DOCUMENT-OCR.md) |

OCR 模型的两种名称共享授权、容量和计量。异步任务和收据使用兼容名称。等价任务在两种名称间切换时，可沿用同一幂等键。

### OvisOCR3 异步任务补充说明

`OvisOCR3`（逻辑名 `ocr.ovisocr3`）通过 `POST /maas/v1/tasks` 暴露单图多模态能力（不使用 `POST /maas/v1/ocr` 快捷入口）：

- `input`：`image` 支持 `artifact_id`、`image_base64`、`image_url` 三选一；可选 `prompt`（1–8000 字符，禁止纯空白，省略时执行默认纯文本 OCR）。
- `parameters`（均可选，未声明字段返回 422）：
  - `max_tokens`：整数 `1..8192`，默认 `4096`（转发上游时映射为 `max_completion_tokens`）。
  - `temperature`：数值 `0.0..1.0`，默认 `0.0`。
  - `response_format`：支持 `{"type":"text"}`、`{"type":"json_object"}` 或 `{"type":"json_schema","json_schema":{"name":"...","schema":{...},"strict":true}}`（其中 `json_schema` 序列化后不超过 16384 字节）。`enable_thinking` 固定关闭，不对外开放。
- 任务成功后，`result` 和下载文件中的 `outputs` 为 `{"text": "..."}`。
- 用量与计费口径：
  - `GET /maas/v1/tasks/{id}` 省略 `usage_type` 时默认返回完整最终收据（`OCRUsage`，同时包含 `successful_images`、真实 `tokens` 以及去重 `id`），与 `GET /maas/v1/tasks/{id}/usage` 一致；若需在轮询时仅取单维度摘要，可传 `?usage_type=images` 或 `?usage_type=tokens`（返回 `{"input_tokens": ..., "output_tokens": ...}`）。
  - `input_tokens` 已包含图片编码后的视觉 token 与 `prompt` token；截断（`finish_reason="length"`）等失败任务不产生收据；收据中的 `model` 字段统一记录规范逻辑名 `ocr.ovisocr3`。
  - 因支持自定义 `prompt` 与最高 `8192` 的 `max_tokens`，单图 token 消耗差异较大，建议下游按 `tokens` 计费（或在下游侧约束用户可用的 `max_tokens`）。

```json
{
  "model": "OvisOCR3",
  "input": {
    "image": { "image_url": "https://example.com/invoice.png" },
    "prompt": "提取发票号码、开票日期和总金额，返回 JSON。"
  },
  "parameters": {
    "max_tokens": 2048,
    "temperature": 0,
    "response_format": { "type": "json_object" }
  },
  "timeout_seconds": 120,
  "max_attempts": 1
}
```

## 8. PP-OCRv4 结果字段

同步content第二次解析后，或异步结果的outputs中：

```json
{
  "text": "示例文字",
  "lines": [{"box": [[0,0],[100,0],[100,20],[0,20]], "text": "示例文字", "score": 0.98}],
  "elapsed_ms": 120.0,
  "node": "GPU-node-identifier"
}
```

text为合并文字；lines为行级文本/框/置信度，空文字图可返回空列表。score范围0–1，不是识别正确保证；box来自识别坐标，当前不提供文档结构或语义还原。node为后端节点/GPU标识，不是客户选择worker的参数。elapsed_ms是后端OCR测量值，不含整个异步排队，也不是计费GPU秒。

异步结果文件的基础字段如下。OCR 用量收据见结果文件的 `metering` 字段。[完整下载响应示例](openapi.yaml)

```json
{
  "outputs": {"text": "", "lines": [], "elapsed_ms": 120.0, "node": "GPU-node-identifier"},
  "model_revision": "registered-ocr-revision",
  "attempt": 1
}
```

上例为 PP-OCRv4 空文字结果示意。按调用路径读取行信息。

| 接口 | 读取方法 |
|---|---|
| `POST /maas/v1/chat/completions` | 再次解析 `choices[0].message.content`，读取 `lines` |
| `POST /maas/v1/ocr` 或 `POST /maas/v1/tasks` | 先取任务 ID，查询任务成功后读取 `result.lines`，或下载结果文件读取 `outputs.lines` |

旧的同步 `/ocr` 已退役。

## 9. 限制、保留与失败语义

以下是默认限制。具体可用容量取决于授权、就绪实例数及运维设置。

| 项目 | 限制或行为 |
|---|---|
| 请求体 | Chat、Responses、`/maas/v1/ocr` 和 `/maas/v1/tasks` 的整个 JSON 请求体默认最多 20 MiB，包含 Base64 编码开销。任务使用 URL 或 `artifact_id` 时上限相同 |
| 图片 | PNG/JPEG，解码后的文件默认最多 10 MiB，每张最多 2,000 万像素。Responses 多图合计 10 MiB，最多 60 张 |
| PDF | 无加密 PDF，1–10 页。文件上传或 `document_url` 下载最多 90 MiB，URL 下载总时限 10 秒。`document_base64` 解码后默认最多 10 MiB |
| 并发 | 见 [Qwen 额度](RESPONSES.md#模型与额度)。同步额度满时可能返回 `429 SYNC_CAPACITY`。异步队列满时返回 `429 QUEUE_FULL`，排队时间计入任务总期限 |
| 输入及结果文件 | 默认分别从上传或创建时起保留 24 小时，过期下载返回 410。活动任务引用保护只影响清理，不延长客户下载期限 |
| 维护及断流 | 暂停接单时可能返回 503。单笔推理无法确认结束时记为 `UNKNOWN`，应先核对收据，避免重复提交 |

任务状态、结果文件和收据分别保存。即使任务为 `SUCCEEDED`，结果文件也可能已过期。请在有效期内下载。

## 10. 错误格式与处理

业务错误包含错误码、说明、重试提示和请求标识。Responses 的服务错误另有 `error.type` 和 `error.param`。后者标明出错参数，无法定位时为 `null`。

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
| 409 IDEMPOTENCY_CONFLICT / MODEL_REVISION_CHANGED | 幂等内容冲突或固定版本变更 |
| 410 RESULT_EXPIRED | 输入/结果已到期或删除 |
| 413 INPUT_SIZE / REQUEST_SIZE / IMAGE_PIXELS | 上传、JSON、解码字节或兼容OCR像素超限 |
| 415 MEDIA_TYPE / IMAGE_FORMAT | 上传媒体类型不允许或兼容OCR格式不支持 |
| 422 INPUT_INVALID / SYNC_INPUT / SYNC_UNSUPPORTED | schema错误、同步格式或模型不支持 |
| 422 IMAGE_BASE64 / IMAGE_INVALID | 兼容OCR的base64或PNG/JPEG内容无效 |
| 422 IMAGE_URL_NOT_ALLOWED / IMAGE_URL_REDIRECT / IMAGE_FETCH_FAILED / IMAGE_ENCODING | 图片URL受限、重定向、下载失败或HTTP压缩不支持 |
| 408 IMAGE_FETCH_TIMEOUT | 兼容OCR输入准备超时，未发送推理 |
| 429 SYNC_CAPACITY / QUEUE_FULL / STORAGE_QUOTA | 并发（单槽模式可能在等待默认3秒后返回）、等待队列或存储额度不足 |
| 503 MAINTENANCE_PAUSED / BACKEND_QUARANTINED | 同步准入暂停或未知执行隔离 |
| 503 UNKNOWN_BACKEND_ACTIVITY | 同步远端完成未确认，不能盲目重发 |
| 503 AUTH_UNAVAILABLE / BINDING_INVALID / STORAGE_FULL / SERVICE_UNAVAILABLE | 鉴权、配置、磁盘或内部服务不可用 |
| 502 OUTPUT_INVALID / OUTPUT_SIZE / OUTPUT_ENCODING | 同步上游响应格式/大小/编码异常 |

此表为常见错误，不是穷举。同步UPSTREAM_REJECTED可能保留被认可的上游4xx；某些版本/网关校验还有专用代码。异步执行失败通常体现在查询所得 error.code，而不是查询HTTP直接返回上述错误状态。

retryable表示错误类型的建议，不是无限重试许可。同步发送结果不明请保留关联信息并联系运维；异步仅用原Idempotency-Key+原body确认接纳，已知任务优先GET。没有通用Retry-After承诺或自动跨渠道切换。

## 11. 用量与收据

成功执行生成一笔最终收据。维护探针不计量。MaaS 提供使用量，扣费由接入方处理。

| 已有信息 | 查询接口 |
|---|---|
| 非流式成功响应头 `X-Usage-ID` | `GET /maas/v1/usages/{ident}` |
| 异步任务 ID | `GET /maas/v1/tasks/{ident}/usage` |
| 流式请求、响应头丢失或批量对账 | `GET /maas/v1/usages`，按入账时间、模型及来源筛选 |

Chat 文本与 Responses 共用 `TextChatUsage` 收据，仅记录输入和输出 token。9B 两个协议的收据会出现在同一模型列表中。Qwen4 的图片用量已包含在输入 token 中。

- 新生成的异步 OCR 结果通过 `metering` 提供用量收据。历史文件可能仍含固定任务计数 `usage`。也可直接调用 `GET /maas/v1/tasks/{ident}/usage` 查询收据。
- 同步单图 OCR 成功时响应头 `X-Usage-ID` 可用于 `GET /maas/v1/usages/{计量ID}` 查询；原 OCR/Chat 响应体不变。
- `successful_images`（单图）与 `successful_pages`（文档）为成功数量，`tokens` 只反映真实上游报告；未上报或无效时 `input_tokens` / `output_tokens` 为 `null` 且 `tokens.status=unavailable`，不代表 0 或免费。
- 结果文件过期不清理收据；账本表当前无自动 TTL。历史旧任务不补账，没有最终收据时返回 `404/USAGE_NOT_AVAILABLE`（`/tasks/{ident}/usage` 任务本身不存在时返回 `404/NOT_FOUND`）。跨 project 不可见。
- 同步没有持久幂等；重复成功推理会有新收据。如需对账或补齐同步请求响应丢失后的账目，请调用 `GET /maas/v1/usages` 按时间范围和游标分页拉取全部最终收据；`GET /maas/v1/usages/{ident}` 与 `GET /maas/v1/tasks/{ident}/usage` 始终返回完整收据，不再支持 `usage_type` 参数。

### 用量列表分页与对账

`GET /maas/v1/usages` 按入账时间与计量 ID 升序（`created_at ASC, id ASC`）返回当前 project 的最终收据，适合定时增量对账以及在同步调用断连丢失 `X-Usage-ID` 后补查：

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

仅任务详情 `GET /maas/v1/tasks/{ident}` 支持 `usage_type` 可选参数（`images` / `pages` / `tokens`）；三个专用用量接口都返回完整收据，不能传 `usage_type`。列表支持前述筛选和分页参数，单条收据查询不接受查询参数。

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

## 12. 相关文档

[调用方手册](../handbooks/USER.md) · [异步 OCR 契约](CONSUMER-OCR.md) · [端到端验收](../../e2e/README.md) · [运维派发上限](DISPATCH-LIMITS.md) · [副本调节](../framework/REPLICA-CONTROL-API.md)

客户推理凭据仅用于业务接口。运维接口使用独立授权。[Batch 批处理](batch.openapi.yaml)仍为草案。
