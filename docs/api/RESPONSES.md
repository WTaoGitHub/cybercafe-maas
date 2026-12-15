# MaaS Responses API 接入指南

`POST /maas/v1/responses` · [客户手册](README.md) · [OpenAPI YAML](openapi.yaml) · [OpenAPI JSON](openapi.json)

使用已有 MaaS 推理凭据调用三款 Qwen。支持无状态文本生成，两款 Qwen4 还支持多图、JSON Schema 以及两者组合。所有支持的输入都可选择流式或非流式。**三款模型均由 MaaS 默认关闭思考，无需额外传参。**

## 快速开始

设置环境变量 `MAAS_BASE_URL` 为管理员交付的入口根地址，不含 `/maas/v1` 和末尾斜线。将 `MAAS_API_KEY` 设为已授权的推理凭据。先查看模型，再提交一笔文本请求。

```bash
curl -sS -H "Authorization: Bearer ${MAAS_API_KEY}" "${MAAS_BASE_URL}/maas/v1/models"

curl -sS -i "${MAAS_BASE_URL}/maas/v1/responses" \
  -H "Authorization: Bearer ${MAAS_API_KEY}" \
  -H "Content-Type: application/json" \
  -d '{"model":"qwen3.5-9b-fp8","input":"17 + 25 等于多少？只回答数字。","max_output_tokens":64}'
```

先检查 HTTP 状态，再检查响应体的 `status`。下面是非流式成功响应的字段节选，ID 和用量仅作示意。

```json
{
  "id": "resp_example",
  "object": "response",
  "model": "qwen3.5-9b-fp8",
  "status": "completed",
  "output": [
    {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "42"}]}
  ],
  "usage": {"input_tokens": 27, "output_tokens": 3, "total_tokens": 30}
}
```

直接使用 HTTP 时，遍历 `output` 中的 `message`，按顺序拼接 `content` 中所有 `type=output_text` 项的 `text`。使用 SDK 时直接读取 `result.output_text`。响应体的 `id` 标识生成结果，查收据请使用响应头 `X-Usage-ID`。

## 模型与额度

| `model` 完整名称 | 文本 | 多图与 Schema | 每个就绪实例的并发 | 总上下文 | `max_output_tokens` 上限 |
|---|---|---|---|---:|---:|
| `qwen3.5-9b-fp8` | 支持 | 不支持 | 与 Chat 共用 20 路 | 2,048 | 2,048 |
| `qwen4-35b-a3b-ud-q4-k-xl` | 支持 | 支持 | 2 路 | 33,792 | 8,192 |
| `qwen4-35b-a3b-ud-iq4-xs` | 支持 | 支持 | 2 路 | 33,792 | 8,192 |

- 就绪实例是已加载模型、可以接单的推理服务。两款 Qwen4 分开计算。各有一个就绪实例时，每款可同时处理两笔请求，合计四笔。流式和非流式共用各自的额度，满载时可能返回 `429 SYNC_CAPACITY`。
- token 是模型处理文本和图片时使用的计量单位。总上下文限制了输入与生成内容合计的 token 数。设置输出上限时，需要给输入、图片和消息模板预留空间。表中是当前部署参数，实际容量随实例就绪状态和运维设置变化。
- 只使用 `GET /maas/v1/models` 返回的授权名称。Qwen4 走 Responses，9B 也可使用 [Chat](README.md#33-同步文本-chat)。这三款模型均不通过异步任务接口提交。

## Python SDK

安装支持 `responses.create` 的 OpenAI Python SDK。以下代码用 `openai==2.54.0` 和本地模拟响应验证过。三个示例共用同一个 `client`。同步调用没有幂等键，示例关闭 SDK 自动重试，以免网络中断时重复执行。

```python
import os
from openai import OpenAI

client = OpenAI(
    base_url=os.environ["MAAS_BASE_URL"].rstrip("/") + "/maas/v1",
    api_key=os.environ["MAAS_API_KEY"],
    max_retries=0,
)
raw = client.responses.with_raw_response.create(
    model="qwen3.5-9b-fp8",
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

### 多图与 JSON Schema

将两张本地 JPEG 命名为 `first.jpg` 和 `second.jpg`。示例把图片按顺序放进同一条消息，在文字中明确要求输出字段。PNG 使用 `data:image/png;base64,` 前缀。只需普通文本时，省略 `text` 参数即可。

```python
import base64
import json
from pathlib import Path

def jpeg_part(path):
    data = base64.b64encode(Path(path).read_bytes()).decode("ascii")
    return {"type": "input_image", "image_url": "data:image/jpeg;base64," + data}

parts = [
    {"type": "input_text", "text": "比较两张图。返回 JSON，在 difference 字段用一句话说明差异。"},
    {"type": "input_text", "text": "图 A"},
    jpeg_part("first.jpg"),
    {"type": "input_text", "text": "图 B"},
    jpeg_part("second.jpg"),
]
fmt = {
    "type": "json_schema",
    "name": "comparison",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {"difference": {"type": "string"}},
        "required": ["difference"],
        "additionalProperties": False,
    },
}
args = {
    "model": "qwen4-35b-a3b-ud-iq4-xs",
    "input": [{"role": "user", "content": parts}],
    "text": {"format": fmt},
    "max_output_tokens": 512,
}
result = client.responses.create(**args)
if result.status == "completed":
    print(json.loads(result.output_text)["difference"])
else:
    print(result.status, result.incomplete_details, result.error)
```

结构化正文仍是字符串。收到完整结果后再解析 JSON，并在业务侧校验字段值。需要精确图片张数时，直接统计请求中 `input_image` 的数量。

### 流式生成

沿用上面的 `client`。流式示例本身会发起一笔新请求。SSE 是服务端在同一 HTTP 连接上逐条发送事件的格式。正文从 `response.output_text.delta` 获取，最终用量从 `response.completed` 的 `response.usage` 获取。

```python
with client.responses.create(
    model="qwen4-35b-a3b-ud-q4-k-xl",
    input="列出三个减少图片上传时间的方法。",
    stream=True,
) as events:
    for event in events:
        if event.type == "response.output_text.delta":
            print(event.delta, end="", flush=True)
        elif event.type == "response.completed":
            print(event.response.usage)
            break
        elif event.type in ("response.incomplete", "response.failed", "error"):
            raise RuntimeError(event.type)
    else:
        raise RuntimeError("流结束时未收到终态事件")
```

多图结构化流式调用可使用 `client.responses.create(**args, stream=True)`。片段可能只包含半个 JSON 字段，在 `response.completed` 时解析 `event.response.output_text`。不要把终态全文再追加到已展示的片段，也不需要等待 Chat 的 `[DONE]`。

## 请求参数

| 字段 | 约束及默认值 |
|---|---|
| `model`、`input` | 必填。`input` 接收非空字符串或 1–128 条消息。角色为 `user`、`system`、`developer` 或 `assistant`。`content` 可为非空字符串，或 1–128 个 `input_text`、`input_image` 内容项 |
| `instructions` | 可选的非空指令字符串 |
| `max_output_tokens` | 正整数，默认 512，按上表限制。Chat 的 `max_tokens`、`min_tokens` 不适用 |
| `temperature`、`top_p` | 可选，分别为 0–2 和大于 0 且不超过 1 |
| `stream`、`store` | 均默认 `false`。`store` 仅允许 `false`。不支持按 ID 续聊、工具或后台任务 |
| `reasoning.effort` | 9B 默认 `none`，可显式指定 `low`、`medium` 或 `high`。两款 Qwen4 只支持关闭 |
| `chat_template_kwargs.enable_thinking` | 布尔值，默认 `false`。不能与 `reasoning` 同传。Qwen4 显式开启会返回 422 |
| `seed` | 仅 Qwen4，整数 0–2,147,483,647。固定种子不保证重复请求逐字相同 |
| `text.format` | 默认普通文本 `{"type":"text"}`。Qwen4 可传 `type=json_schema`、`name`、`schema`，另可选传 `strict`（默认 `false`）和 `description`（最多 1,024 字符） |

SDK 传递扩展字段时使用 `extra_body`，例如 `extra_body={"seed": 42}`。9B 可直接传 `reasoning={"effort": "low"}`。仅传本页列出的字段。不要套用 Chat 的 `messages`、`response_format` 或 `stream_options`。

**图片限制**　每次最多 60 张，支持内嵌 JPEG/PNG data URL。`image_url` 直接填字符串，`detail` 可省略或设为 `auto`。不支持远程地址和文件 ID。每张最多 2,000 万像素，解码后的文件合计最多 10 MiB，整个 JSON 请求体最多 20 MiB。

**Schema 限制**　名称由 1–64 个英文字母、数字、下划线或连字符组成。每个节点都要声明 `type`。支持对象属性与必填项、数组、枚举、数值范围和长度约束等子集，最多 64 KiB、12 层、512 个节点。不支持 `$ref`、正则和递归定义。详见[字段校验](../../maas_platform/responses_connector.py)。

## 用量、截断与重试

| 非流式状态 | 流式事件 | 如何处理 |
|---|---|---|
| `completed` | `response.completed` | 读取正文与用量。每次成功生成一笔同步收据，流式在发送完成事件前入账 |
| `incomplete` | `response.incomplete` | 查看 `incomplete_details.reason` 和实际 `usage`。输出可能截断，不产生成功收据 |
| `failed` | `response.failed` | 本次失败，不产生成功收据 |
| 请求超时或无法确认终态 | `error` 或未收到终态就断流 | 保留请求 ID 和时间，先核对已入账收据。服务端可能已完成，重发可能重复计量 |

非流式成功时，从响应头读取 `X-Usage-ID`，赋给下方的 `USAGE_ID`。流式响应头发出时收据尚未生成，用第二条命令按来源和模型查列表。

```bash
curl -sS -H "Authorization: Bearer ${MAAS_API_KEY}" "${MAAS_BASE_URL}/maas/v1/usages/${USAGE_ID}"
curl -sS -H "Authorization: Bearer ${MAAS_API_KEY}" \
  "${MAAS_BASE_URL}/maas/v1/usages?source_type=sync&model=qwen4-35b-a3b-ud-q4-k-xl&limit=100"
```

第一条命令返回的收据示例如下。`id` 与响应头 `X-Usage-ID` 一致。

```json
{
  "id": "usage_sync_example",
  "source_type": "sync",
  "source_id": "example",
  "status": "final",
  "model": "qwen3.5-9b-fp8",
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
- **用量缺失**　成功响应未上报用量或数字无效时，仍生成收据。`tokens.status=unavailable`，数量为 `null`，不能按零用量结算。
- **分页对账**　用 `start_time` 和 `end_time` 限定入账时间范围，按收据 `id` 去重。9B 的 Chat 与 Responses 共用同步来源，同一模型并发请求不能只凭时间确定对应关系。见[列表分页规则](README.md#用量列表分页与对账)。
- **错误处理**　401/403 检查凭据和授权，413 缩小输入，422 核对模型能力与字段，429 并发已满时限制并发并退避。先检查 HTTP 状态和 `Content-Type`，代理错误可能返回 HTML。见[错误码](README.md#10-错误格式与处理)。
