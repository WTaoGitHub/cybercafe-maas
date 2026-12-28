<a name="maas-responses-api-接入指南"></a>

# Responses 公共协议

`POST /maas/v1/responses` · [客户手册](README.md) · [OpenAPI YAML](openapi.yaml) · [OpenAPI JSON](openapi.json)

[`Qwen3.5-9B-FP8-POA`](TEXT.md) 和[两款 Qwen4](MULTIMODAL.md) 均支持无状态文本生成，可选流式或非流式。**三款模型均固定关闭思考，无需额外传参。** 如需多图输入、按 JSON Schema 输出或同时使用这两项能力，请选择[模型与额度](#模型与额度)表中的任一款 Qwen4。

## 快速开始

按[接入说明](README.md#base-url)设置环境变量。以下示例用 `Qwen3.5-9B-FP8-POA` [计算 17 + 25](TEXT.md#responses)。如需图片输入，见 [`Qwen4-35B-A3B-Lite-EDL` 的多图请求](MULTIMODAL.md#多图与-json-schema)。

先检查 HTTP 状态，再检查响应体的 `status`。下面是非流式成功响应的字段节选，ID 和用量仅作示意。

```json
{
  "id": "resp_example",
  "object": "response",
  "model": "Qwen3.5-9B-FP8-POA",
  "status": "completed",
  "output": [
    {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "42"}]}
  ],
  "usage": {"input_tokens": 27, "output_tokens": 3, "total_tokens": 30}
}
```

直接使用 HTTP 时，遍历 `output` 中的 `message`，只处理含 `content` 数组的消息。按顺序拼接其中 `type=output_text` 且 `text` 为字符串的项。成功完成只保证至少有一项符合条件。使用 SDK 时直接读取 `result.output_text`。响应体的 `id` 标识生成结果，查收据请使用响应头 `X-Usage-ID`。

**多轮对话**　请提取上一轮的回复正文，用非空字符串或 `input_text` 内容项构造 `assistant` 历史消息。将上一轮的 `response.output` 原样追加到 `input`，或直接传入 `output_text` 内容项，都会返回 `422 SYNC_INPUT`。完整请求见 OpenAPI 的 `textHistory` 示例。

## 模型与额度

| `model` 完整名称 | 文本 | 多图与 Schema | 每个就绪实例的并发 | 每个请求的上下文（token） | `max_output_tokens` 请求参数最大值 |
|---|---|---|---|---:|---:|
| `Qwen3.5-9B-FP8-POA` | 支持 | 不支持 | 与 Chat 共用 20 路 | 2,048 | 2,048 |
| `Qwen4-35B-A3B-Lite-EDL` | 支持 | 支持 | 与 Chat 共用 2 路 | 33,792 | 由引擎按实际输入计算 |
| `Qwen4-35B-A3B-Lite-EDL-NVFP4` | 支持 | 支持 | 与 Chat 共用 2 路 | 33,792 | 由引擎按实际输入计算 |

- 就绪实例是已加载模型、可以接单的推理服务。两款 Qwen4 各自计算并发额度，每个就绪实例可同时处理两笔请求。同一模型的流式和非流式请求共享额度，满载时可能返回 `429 SYNC_CAPACITY`。
- token 是模型处理文本和图片时使用的计量单位。每个请求的输入和输出共用上下文，并发请求各自计算。表中是当前部署参数，实际容量随实例就绪状态和运维设置变化。
- 两款 Qwen4 的 `max_output_tokens` 均支持正整数，默认 512。引擎要求输入（含图片、文字和消息模板）与申请的输出之和不超过 33,784 token，另预留 8 个位置。收到提示上下文不足的 `400 UPSTREAM_REJECTED` 时，请缩短输入或降低申请值。见[60 张图的预算示例](MULTIMODAL.md#单次请求的输出预算)。
- `Qwen3.5-9B-FP8-POA` 的输入包含指令、历史消息和聊天模板。输入不足 2048 token 时，引擎按 `min(请求上限, 2048 - 输入 token 数)` 限制输出。输入 1800 token 时，默认上限 512 会缩至 248。响应中的 `max_output_tokens` 可回显调整后的上限，实际输出量见 `usage.output_tokens`。输入达到或超过 2048 token 时返回 `400 UPSTREAM_REJECTED`，请求上限超过 2048 时返回 `422 SYNC_INPUT`。
- 通过 `GET /maas/v1/models` 查看已授权的模型。也可使用 Chat，见 [`Qwen3.5-9B-FP8-POA` 的文本示例](TEXT.md#文本-chat)和 [`Qwen4-35B-A3B-Lite-EDL` 的多图示例](MULTIMODAL.md#chat-completions)。表中三款模型均不通过异步任务接口提交。

## Python SDK

安装支持 `responses.create` 的 OpenAI Python SDK。以下代码用 `openai==2.54.0` 和本地模拟响应验证过。下方文本和流式示例共用同一个 `client`。同步调用没有幂等键，示例关闭 SDK 自动重试，以免网络中断时重复执行。

```python
import os
from openai import OpenAI

client = OpenAI(
    base_url=os.environ["MAAS_BASE_URL"].rstrip("/") + "/maas/v1",
    api_key=os.environ["MAAS_API_KEY"],
    max_retries=0,
)
raw = client.responses.with_raw_response.create(
    model="Qwen3.5-9B-FP8-POA",
    input="用一句话解释什么是显存。",
    max_output_tokens=128,
)
result = raw.parse()
if result.status == "completed":
    print(result.output_text, result.usage)
    print(raw.headers.get("X-Usage-ID"))  # 保存此 ID，用于查询收据
else:
    print(result.status, result.incomplete_details, result.error)
```

沿用上例的 `result`。回复完成且正文非空时，将原问题、回复和追问按顺序放入 `history`，作为下一次请求的 `input`。

```python
if result.status == "completed" and result.output_text:
    history = [{"role": "user", "content": "用一句话解释什么是显存。"}]
    history.append({"role": "assistant", "content": result.output_text})
    history.append({"role": "user", "content": "它和内存有什么区别？"})
```

### 多图与 JSON Schema

见[多模态生成的完整 Python 示例](MULTIMODAL.md#多图与-json-schema)。

### 流式生成

沿用上面的 `client`。流式示例本身会发起一笔新请求。SSE 是服务端在同一 HTTP 连接上逐条发送事件的格式。中间事件可能缺少 `sequence_number`、索引、`delta` 或整个快照。增量适合预览，完整正文以 `response.completed` 中的 `response.output` 为准。终态用量也可能缺失。

```python
with client.responses.create(
    model="Qwen4-35B-A3B-Lite-EDL",
    input="列出三个减少图片上传时间的方法。",
    stream=True,
) as events:
    for event in events:
        if event.type == "response.output_text.delta":
            delta = getattr(event, "delta", None)
            if isinstance(delta, str):
                print(delta, end="", flush=True)
        elif event.type == "response.completed":
            # 用完成事件的正文替换预览，避免重复追加。
            final_text = event.response.output_text
            print(getattr(event.response, "usage", None))
            break
        elif event.type in ("response.incomplete", "response.failed", "error"):
            raise RuntimeError(event.type)
    else:
        raise RuntimeError("流结束时未收到终态事件")
```

上例使用 `Qwen4-35B-A3B-Lite-EDL`。纯文本请求也可将 `model` 改为 `Qwen3.5-9B-FP8-POA`。多图流式输出的 JSON 解析见[多模态响应](MULTIMODAL.md#响应与计量)。

## 请求参数

| 字段 | 约束及默认值 |
|---|---|
| `model`、`input` | 必填。`input` 接收非空字符串或 1–128 条消息。每条消息的 `content` 可为非空字符串或 1–128 个内容项。见下方的消息限制 |
| `instructions` | 可选的非空指令字符串 |
| `max_output_tokens` | 正整数，默认 512，按上表限制。Chat 的 `max_tokens`、`min_tokens` 不适用 |
| `temperature`、`top_p` | 可选，分别为 0–2 和大于 0 且不超过 1 |
| `stream`、`store` | 均默认 `false`。`store` 仅允许 `false`。不支持按 ID 续聊、工具或后台任务 |
| `reasoning.effort` | 仅接受 `none`，传 `low`、`medium` 或 `high` 返回 422 |
| `chat_template_kwargs.enable_thinking` | 仅接受 `false`。传 `true` 或与 `reasoning` 同传均返回 422 |
| `seed` | 仅两款 Qwen4 支持，整数 0–2,147,483,647。`0` 是有效种子，省略或传 `null` 时不指定种子。固定种子可提高输出一致性，但不保证逐字复现 |
| `text.format` | 默认普通文本 `{"type":"text"}`。仅两款 Qwen4 支持 `{"type":"json_object"}` 和 `type=json_schema`。只有 `json_schema` 需要 `name`、`schema`，另可选传 `strict`（默认 `false`）和 `description`（最多 1,024 字符） |

当 `input` 是消息数组时，按 `model` 检查以下限制。违反角色限制时返回 `422 SYNC_INPUT`，`error.param=input`。

| `model` | 必须包含 `user` 消息 | 支持的内容项 |
|---|---|---|
| `Qwen3.5-9B-FP8-POA` | 是 | 仅 `input_text` |
| `Qwen4-35B-A3B-Lite-EDL` | 否 | 所有角色都可用 `input_text`。仅 `user` 和 `assistant` 可用 `input_image`，`system` 和 `developer` 仅接受文本 |
| `Qwen4-35B-A3B-Lite-EDL-NVFP4` | 否 | 所有角色都可用 `input_text`。仅 `user` 和 `assistant` 可用 `input_image`，`system` 和 `developer` 仅接受文本 |

SDK 传递扩展字段时使用 `extra_body`，例如 `extra_body={"seed": 42}`。仅传本页列出的字段。不要套用 Chat 的 `messages`、`response_format` 或 `stream_options`。

只需 JSON 对象时，传 `"text":{"format":{"type":"json_object"}}`，在提示词中说明期望的字段。非流式检查 `status=completed`，流式等到 `response.completed`，再解析拼接后的正文。截断时正文可能只有半个对象。多图数量、图片大小和 JSON Schema 支持范围见[多模态生成的限制](MULTIMODAL.md#限制与错误)。

## 用量、截断与重试

收到 [429 或 503](README.md#同步推理的-429-和-503) 时，先按 HTTP 状态、`error.code` 和 `error.retryable` 判断是否可以重试。`503 CAPACITY_UNAVAILABLE` 表示尚未派发。遇到 `503 UNKNOWN_BACKEND_ACTIVITY` 时，推理结果未知，禁止自动重发。

| 非流式状态 | 流式事件 | 如何处理 |
|---|---|---|
| `completed` | `response.completed` | 读取正文与用量。每次成功生成一笔同步收据，流式在发送完成事件前入账 |
| `incomplete` | `response.incomplete` | 仅当 `incomplete_details.reason=max_output_tokens` 时，按实际用量写入一笔同步收据。其他原因或原因缺失时不生成收据 |
| `failed` | `response.failed` | 本次失败，不产生成功收据 |
| 超时且结果未确认时返回 `503 UNKNOWN_BACKEND_ACTIVITY` | 开流前同非流式，开流后收到 `error` 或断流 | 保留请求 ID 和时间，先核对已入账收据。服务端可能已完成，重发可能重复计量 |

[同步时限](README.md#生成模型同步超时)按模型区分，`Qwen3.5-9B-FP8-POA` 为 60 秒，两款 Qwen4 均为 300 秒。流式请求等待首次正文和后续正文的时限相同，Qwen3.5 每次最多等 30 秒，Qwen4 每次最多等 120 秒。流式和非流式共用同一总时限，收到分片不会延长总时限。

三款 Qwen 模型达到输出上限时，Responses 与 Chat 的 `finish_reason=length` 一样按实际用量计量。响应仍为 `incomplete`，请勿把截断的正文当作完整 JSON 解析。上游用量缺失或无效时，收据标记 `tokens.status=unavailable`，不估算用量。

非流式正常完成或因输出上限截断时，从响应头读取 `X-Usage-ID`，赋给下方的 `USAGE_ID`。流式在发送对应终态事件前入账，不返回此响应头。可用调用方发送的 `X-Request-ID` [按请求号查询](README.md#按请求号查询同步用量)，或用第二条命令按来源和模型查列表。

```bash
curl -sS -H "Authorization: Bearer ${MAAS_API_KEY}" "${MAAS_BASE_URL}/maas/v1/usages/${USAGE_ID}"
curl -sS -H "Authorization: Bearer ${MAAS_API_KEY}" \
  "${MAAS_BASE_URL}/maas/v1/usages?source_type=sync&model=Qwen4-35B-A3B-Lite-EDL&limit=100"
```

第一条命令返回的收据示例如下。`id` 与响应头 `X-Usage-ID` 一致。

```json
{
  "id": "usage_sync_example",
  "source_type": "sync",
  "source_id": "example",
  "status": "final",
  "model": "Qwen3.5-9B-FP8-POA",
  "revision": "example-revision",
  "recorded_at": "2026-12-15T08:00:00Z",
  "tokens": {
    "status": "available",
    "input_tokens": 27,
    "output_tokens": 3,
    "source": "upstream_reported",
    "reason": null
  }
}
```

- **计量口径**　收据 `tokens.input_tokens` 和 `tokens.output_tokens` 分别取上游 `usage.input_tokens` 与 `usage.output_tokens`。图片和缓存已包含在输入量中，思考已包含在输出量中，不再累加。没有单独的按张计量。
- **部分用量**　非流式响应和流式终态事件都保留上游的 `usage`。例如，上游只返回 `{"input_tokens":7}`，客户端仍会收到这个对象。MaaS 不补齐输出计数。只要输入、输出计数有效，缺少总量或明细都不影响计量。
- **收据用量不可用**　对于应生成收据的请求，`usage` 缺失或为 `null` 时，`tokens.reason` 为 `UPSTREAM_USAGE_ABSENT`。若 `usage` 是空对象、缺少输入或输出计数、计数无效，或上报总量与两者之和不符，则为 `UPSTREAM_USAGE_INVALID`。这两种情况下 `tokens.status=unavailable`，输入、输出计数均为 `null`，不能按零用量结算。
- **分页对账**　用 `start_time` 和 `end_time` 限定入账时间范围，按收据 `id` 去重。同一模型的 Chat 与 Responses 共用同步来源，同一模型并发请求不能只凭时间确定对应关系。见[列表分页规则](README.md#用量列表分页与对账)。
- **错误处理**　401/403 检查凭据和授权，413 缩小输入，422 核对模型能力与字段，429 和 503 按[同步重试规则](README.md#同步推理的-429-和-503)处理。先检查 HTTP 状态和 `Content-Type`，代理错误可能返回 HTML。见[错误码](README.md#错误格式与处理)。
