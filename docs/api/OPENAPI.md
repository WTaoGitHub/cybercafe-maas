# OpenAPI / Swagger 接口文档

[客户手册](README.md) · [Responses 公共协议](RESPONSES.md) · [模型与并发](RESPONSES.md#模型与额度) · [用量对账](README.md#用量列表分页与对账)

本文于 2026-12-23 更新，对应 `info.version` 为 `2026-12-23` 的客户规范。两种格式均为 OpenAPI **3.1.0**，可导入支持 3.1 的 Swagger Editor 或 Swagger UI。 [openapi.yaml](openapi.yaml) · [openapi.json](openapi.json)

规范覆盖 14 个客户操作，均使用 Bearer 推理 Key 鉴权。管理员在服务端将 Key 绑定到 `project`，任务、文件、幂等键空间和用量收据均按项目隔离。

**生成客户端时请注意**　`POST /maas/v1/chat/completions` 的 `operationId` 从 `maasChatOCR` 改为 `createChatCompletion`。HTTP 路径和请求格式不变。若生成工具按 `operationId` 命名方法，重新生成后请同步更新调用处。

三款 [Qwen 模型](README.md#qwen-模型-id)的请求可使用内部或对外 ID，响应统一返回对外 ID。若客户端按枚举值校验响应的 `model`，请更新生成的类型和流式分片校验。

## 按模型组选择请求示例

导入统一规范后，在对应的 POST 操作下选择请求示例。下表列出示例键，预览工具也可能显示中文标题。表中路径相对于 `/maas/v1`。

调用 `Qwen4-35B-A3B-Lite-EDL-NVFP4` 时可直接选择 `visionNVFP4`。Chat 示例提交蓝、红两张图片并指定 JSON 结构，Responses 示例提交纯文本。其他多模态示例也可替换 `model` 使用。

用 `Qwen4-35B-A3B-Lite-EDL` 调用 `/responses` 时，双图示例 `visionJsonObject` 只要求 JSON 对象，`visionSchema` 还约束字段。给 `visionJsonObject` 加上 `"stream": true` 可对照 `visionJsonObjectStream` 查看流式结果。

在 Chat 和 Responses 中，选择 `visionSeed` 可查看 `Qwen4-35B-A3B-Lite-EDL` 的随机种子用法。示例使用相同提示词和 `"seed": 42`。固定种子不保证两次生成的正文完全一致。

| 模型组 | 操作与示例 | 成功后读取 |
|---|---|---|
| [多模态生成](MULTIMODAL.md) `Qwen4-35B-A3B-Lite-EDL` | `/responses` 的 `visionSchema` 或 `stream`，`/chat/completions` 的 `visionChat` 或 `visionChatStream` | Responses 取 `output`，Chat 取 `choices` |
| [纯文本生成](TEXT.md) `Qwen3.5-9B-FP8-POA` | `/responses` 的 `text`，`/chat/completions` 的 `textChat` 或 `textChatStream` | Responses 取 `output`，Chat 取 `choices` |
| [通用文字识别](CONSUMER-OCR.md) | `/chat/completions` 的 `chatOCR`，`/ocr` 的 `base64`，`/tasks` 的 `inlineBase64` | 同步二次解析 `choices[0].message.content`，异步取 `result.lines` |

异步示例先返回任务 ID。用 [`GET /maas/v1/tasks/{ident}`](README.md#get-maasv1tasksident) 查询结果。

### 对照生成请求和成功响应

Chat 的 `textChat`、`textChatStream`、`visionChat`、`visionChatStream` 和 `visionReport` 均有同名响应。文本示例计算 17 + 25，双图示例按顺序识别蓝色和红色。`visionReport` 使用[季度服务报告](../../tests/ovisocr3/fixtures/service-report.png)，将 `choices[0].message.content` 解析为 JSON 后可读取报告编号等四个字段。

| Responses 输入 | 非流式请求 → 响应 | 流式请求 → 响应 |
|---|---|---|
| `Qwen3.5-9B-FP8-POA` 计算 17 + 25 | `text` → `textCompleted` | `textStream` → `textCompletedStream` |
| `Qwen4-35B-A3B-Lite-EDL` 计算 17 + 25 | `visionText` → `visionCompleted` | `stream` → `visionCompletedStream` |
| `Qwen4-35B-A3B-Lite-EDL` 双图颜色识别 | `visionSchema` → `visionJsonSchemaCompleted` | `visionSchemaStream` → `visionJsonSchemaStream` |

以上示例显式设置了 Responses 的输出上限和温度。省略 `max_output_tokens` 时 MaaS 默认传 512，省略 `temperature` 时由上游决定。示例中的标识、时间、用量、性能数据和分片仅作示意。

## 接口索引

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| POST | `/maas/v1/ocr` | 异步提交 PP-OCRv4 单图任务，固定总期限 120 秒。`Idempotency-Key` 可选，新任务返回 `202`，幂等复用返回 `200`。 |
| POST | `/maas/v1/chat/completions` | [文本和多图生成](MULTIMODAL.md#chat-completions)均支持流式。单图 OCR 仅非流式。 |
| POST | `/maas/v1/responses` | [无状态生成](RESPONSES.md)，支持流式和非流式。多图和 JSON Schema 请使用 `Qwen4-35B-A3B-Lite-EDL`。 |
| POST | `/maas/v1/artifacts` | 上传文件原始字节，取得文件 ID。 |
| GET | `/maas/v1/artifacts/{ident}` | 下载输入文件或任务结果。 |
| POST | `/maas/v1/tasks` | 使用 `Idempotency-Key` 提交异步任务。 |
| GET | `/maas/v1/tasks/{ident}` | 查询任务状态、结果和用量。 |
| POST | `/maas/v1/tasks/{ident}/cancel` | 取消任务或请求取消。 |
| GET | `/maas/v1/models` | 查询当前凭据可见的模型。 |
| GET | `/maas/v1/models/{model_id}` | [模型详情](README.md#模型详情)，`operationId=getModel`。示例 `qwen4` 和 `ppOCRv4` 展示同步与异步入口、选项和限制。 |
| GET | `/maas/v1/usages` | 按入账时间分页查询最终用量收据。 |
| GET | `/maas/v1/usages/{ident}` | 按收据 ID 查询最终用量，支持同步响应头中的 `X-Usage-ID`。 |
| GET | `/maas/v1/usage-requests/{request_id}` | [按调用方请求号查询同步计量状态及收据](README.md#按请求号查询同步用量)。 |
| GET | `/maas/v1/tasks/{ident}/usage` | 按任务 ID 查询最终用量收据。 |

## 阅读与使用

1. 用 Swagger UI 或支持 OpenAPI 3.1 的客户端导入 YAML 或 JSON。把服务器地址替换成管理员提供的业务根地址。规范路径已含 `/maas/v1`。
2. 在 Authorize 中输入推理凭据，不要把真实密钥写入文件。先调用 `GET /maas/v1/models`，再将选中的 ID 填入 `GET /maas/v1/models/{model_id}`。按 `endpoints` 选择推理入口。详情返回 200 不预留并发名额，也不保证推理可用。
3. 展开 `POST /maas/v1/responses`，选择 `text` 试用 `Qwen3.5-9B-FP8-POA` 的文本生成。使用 `Qwen4-35B-A3B-Lite-EDL` 时，选择 `stream` 查看流式文本，选择 `visionSchema` 按指定格式生成 JSON。`visionSchema` 内嵌两张纯色 PNG。每次执行都会发起真实推理。
4. “Try it out” 要求浏览器能访问目标地址并信任证书。若受跨域策略限制，用 [curl 或 Python](RESPONSES.md#快速开始)。遇到代理错误先检查 HTTP 状态和 `Content-Type`，部分错误页可能为 HTML。

**两款 Qwen4 的图片限制**　Responses 和 Chat 每次请求最多支持 60 张图片，所有图片经 Base64 解码后的文件大小合计不能超过 10 MiB。图片和文字都占用[单次请求的上下文](MULTIMODAL.md#单次请求的输出预算)。

在 `POST /maas/v1/chat/completions` 下选 `visionChat`，可直接提交蓝、红两张内嵌图片。预期 `choices[0].message.content` 是包含 `first` 和 `second` 的 JSON 字符串。`visionChatStream` 使用相同输入并请求用量分片。见[双图示例](MULTIMODAL.md#chat-completions)。

[同步时限](README.md#生成模型同步超时)按模型区分，`Qwen3.5-9B-FP8-POA` 为 60 秒，两款 Qwen4 均为 300 秒。流式请求等待首次正文和后续正文的时限相同，Qwen3.5 每次最多等 30 秒，Qwen4 每次最多等 120 秒。客户端总超时还需留出上传、等待准入和传输时间。

### 生成客户端时注意可选字段

- 同步推理遇到 [429 或 503](README.md#同步推理的-429-和-503) 时，同时检查 HTTP 状态、`error.code` 和 `error.retryable`。`503 CAPACITY_UNAVAILABLE` 表示尚未派发，可有限退避重试。`503 UNKNOWN_BACKEND_ACTIVITY` 和 `503 SERVICE_UNAVAILABLE` 均返回 `retryable=false`，禁止自动重发。对接旧版服务时，即使后者提示可重试，也请先核对收据。
- 三款 Qwen 模型的 Chat 响应中，`id`、`created` 和 `choices[0].index` 在非流式响应和流式分片中均可省略。非流式先检查 `message.content` 是否为字符串，再读取正文。
- Chat 流中先检查 `error`。普通分片含 `object`、`model`、`choices`。仅当 `choices` 非空时读取 `choices[0].delta`，其中的 `content` 也可能缺失。用量分片的 `choices` 为空数组。
- Responses 非流式响应和流式终态中的 `response` 对象都含 `id`、`object`、`model`、`status`、`output`。仅 `completed` 保证至少一条消息含字符串正文。其他输出项可能缺字段。
- Responses 的非终态 `response.*` 事件只保证 `type`。快照、序号、索引和增量正文等都可能缺失。若提供非空 `response`，MaaS 检查 `id` 并写入 `model`。
- 两个接口都透传上游的 `usage`，可能只含部分字段、为 `null` 或缺失。读取前逐项检查计数。流式 Chat 需设置 `stream_options.include_usage=true` 才能收到用量分片。
- [最终收据](RESPONSES.md#用量截断与重试)的 `tokens.input_tokens` 和 `tokens.output_tokens` 两个键始终存在。上游漏报任一计数时，两者均为 `null`，`tokens.status` 为 `unavailable`。

## Responses 和 Chat 的流式响应

`stream=true` 时响应类型为 `text/event-stream`。服务端通过同一 HTTP 连接分段发送事件。不同接口的结束标记不同。

| 接口 | 获取正文 | 如何确认成功 | 上游用量 |
|---|---|---|---|
| Responses | 增量可选，完整正文取完成事件的 `response.output` | 收到 `response.completed` 表示正文生成完成 | 从 `response.completed` 或 `response.incomplete` 读取 `response.usage` |
| Chat Completions | `choices[0].delta.content` | 收到 `data: [DONE]` | 传 `stream_options.include_usage=true` 后读取结束前的用量分片 |

Responses 因 `max_output_tokens` 截断时，在发送 `response.incomplete` 前按实际用量写入一笔成功收据，正文仍可能不完整。其他未完成原因或 `response.failed` 不产生收据。收到 `error` 或终态前断开连接时，先核对收据，避免自动重发。PP-OCRv4 同步 Chat 只支持非流式。见 [Responses 示例](RESPONSES.md#流式生成) 和 [Chat 示例](TEXT.md#流式响应)。

## 用量查询

同步 Chat 和 Responses 可传 `X-Request-ID`。断连后用发出的值查询 `getUsageRequest`，见[按请求号查询同步用量](README.md#按请求号查询同步用量)。示例 `sameRequestId` 中同号有两次执行，`final` 项带完整收据，`pending` 项的 `usage` 为 `null`。同号不防重，空页示例 `emptyPage` 只适用于有效游标续页。流式 Chat 即使返回用量分片，收据中的计数仍可能因上游重复报告等异常标记为不可用。

无号调用仍正常计量。可按收据 ID、任务 ID 查最终收据，或用 `GET /maas/v1/usages` 按 `source_type`（`task` 或 `sync`）及 `model` 筛选。`start_time` 和 `end_time` 限定含起点、不含终点的入账时间窗口。翻页时将上一页的 `next_cursor` 原样传给 `cursor`，保持筛选条件不变。定时对账请[重叠拉取并按收据 ID 去重](README.md#用量列表分页与对账)。

仅任务详情 `GET /maas/v1/tasks/{ident}` 支持 `usage_type` 筛选（`images` 或 `tokens`）。省略时返回完整的最终收据，尚无最终收据时 `usage` 为 `null`。三款 Qwen 模型的 Chat 和 Responses 共用 `TextChatUsage`，只计输入、输出 token，PP-OCRv4 的 token 用量状态为 `unavailable`。

## 生成和校验

从仓库根目录运行下列命令。客户规范由脚本生成，修改示例或接口说明时请同步更新生成源。只检查现有文件时运行最后一条即可。

```bash
.venv-maas/bin/python -B scripts/api/export_openapi.py
.venv-maas/bin/python -B scripts/api/validate_openapi.py --write-yaml
.venv-maas/bin/python -B scripts/api/validate_openapi.py
```

校验器需要 `openapi-spec-validator` 和 `pyyaml`，会核对标准格式、JSON 与 YAML 一致性、业务路由、代理白名单、响应头、引用与示例。此过程不连接推理服务。

还可用 [SDK 校验脚本](../../scripts/api/check_model_sdk.py)离线检查两份模型详情示例、兼容名和 404。Python 环境需安装 `openai` 和 `httpx`，Node.js 需能从仓库根目录加载 `openai` 包。已验证的 SDK 版本分别为 Python 2.54.0 和 Node.js 7.77.0。脚本使用模拟传输，无需凭据。

```bash
python -B scripts/api/check_model_sdk.py
```

<a name="openapi-preview空白问题修复2026-11-02"></a>

## 其他规范与工具

- 运维使用独立授权和规范。见[派发上限](DISPATCH-LIMITS.md)、[派发 OpenAPI](dispatch-limits.openapi.yaml) 和[调节器](replica-regulator.openapi.yaml)。
- 旧 `POST /ocr` 已退役，异步单图使用 [`POST /maas/v1/ocr`](CONSUMER-OCR.md#当前异步接口)。
- 生成 curl 后，检查授权头和服务器地址。异步任务需替换示例文件 ID，为每笔新任务生成独立幂等键，重试同一笔时沿用键和请求体。历史示例中的资源 ID 不可复用。
- 如果 VS Code 的 OpenAPI Preview 空白，可用插件自带的解析器检查两份规范能否打包。相关历史示例见[脱敏记录](examples/real-responses-20261102.json)。

```bash
node scripts/api/check_preview_bundle.cjs /absolute/path/to/plugin/node_modules/@apidevtools/json-schema-ref-parser
```
