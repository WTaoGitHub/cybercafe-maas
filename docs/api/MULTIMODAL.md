# 多模态生成

[全部模型组](README.md#按模型组接入) · [接入与认证](README.md#接入信息) · [Responses 参数](RESPONSES.md#请求参数) · [用量与收据](README.md#用量与收据)

## 支持的模型

通过 [Chat Completions](#chat-completions) 或 [Responses](#多图与-json-schema) 发送文字、一张或多张图片。两种接口都支持流式和结构化输出，每个就绪实例共用 2 路并发。需要按页解析 PDF 时用[文档解析](DOCUMENT.md)。

| `model` | 输入 | 输出 |
|---|---|---|
| `Qwen4-35B-A3B-Lite-EDL` | 文本、JPEG、PNG | 文本或 JSON，可流式 |
| `Qwen4-35B-A3B-Lite-EDL-NVFP4` | 文本、JPEG、PNG | 文本或 JSON，可流式 |

调用 NVFP4 时，将下方示例的 `model` 改为 `Qwen4-35B-A3B-Lite-EDL-NVFP4`。两款模型各有独立的并发额度，模型列表、详情、推理响应和用量收据均使用对应的对外 ID。原输入名 `Qwen4-35B-A3B-Lite` 已停用。详见 [Qwen 模型 ID](README.md#qwen-模型-id)。

通过公网网关调用时，请使用该网关模型列表中的名称。网关维护独立的计价目录，若仍将已停用的名称转发至 MaaS，请联系网关维护方更新映射。

## 单次请求的输出预算

`Qwen4-35B-A3B-Lite-EDL` 每路上限为 **49,152 token**，`Qwen4-35B-A3B-Lite-EDL-NVFP4` 每路上限为 **33,792 token**。token 是模型计量文字和图片的单位。两路并发时各自独立计算。

Chat 的 `max_completion_tokens`（兼容 `max_tokens`）和 Responses 的 `max_output_tokens` 都接受正整数，默认 512。两款模型都由 Basalt 引擎在套用消息模板、处理图片和文字后检查整笔请求，并预留 8 个位置。

**可申请的输出上限 = 该模型每路上限 − 实际输入 token 数 − 8**。申请 8,192 时，EDL 输入最多 40,952，EDL-NVFP4 输入最多 25,592。EDL 实测输入 46,004 时，最多可申请 3,140。即使只需回答一个字母，引擎也会按申请值检查。超限时返回 `400 UPSTREAM_REJECTED`，提示上下文不足。请缩短输入或降低申请值后再提交。

**60 张图能否生成 8,192 token，取决于实际输入量。** 下表为此前每路 33,792 时的历史数据。[同一请求的对照测试](../../results/qwen4-video-20261214/STRATA.md)中，Strata 将 JSON Schema 写入提示词，因此比该次测试的 Basalt-Ada 多计了 1,936 token。

| 推理引擎 | 输入 token 数 | 剩余上下文 | 请求输出上限为 8,192 时 |
|---|---:|---:|---|
| Basalt-Ada（Q4_K_XL） | 24,884 | 8,908 | 扣除 8 个预留位置后可申请 8,900，本次上限为 8,192 |
| Strata（对照测试） | 26,820 | 6,972 | 引擎另预留 8 个位置后，最多输出 6,964 token |

两种接口的[同步总时限均为 300 秒](README.md#生成模型同步超时)。流式首次正文与后续正文停顿各限 120 秒。即使上下文充足，也可能在生成到上限前超时。

## 快速开始

设置 [MaaS 环境变量](README.md#base-url)，安装 OpenAI Python SDK（示例使用 `openai==2.54.0`）。JSON Schema 用来声明返回对象必须包含哪些字段及其类型，方便程序读取。

| 选择协议 | 请求 | 图片字段 | 结构化输出 | 流式结束 |
|---|---|---|---|---|
| Chat | `POST /maas/v1/chat/completions`，传 `messages` | `image_url.url` | `response_format.json_schema` | `[DONE]` |
| Responses | `POST /maas/v1/responses`，传 `input` | `image_url` 字符串 | `text.format` | `response.completed` |

以下两种示例独立运行，准备本地图片 `first.jpg` 和 `second.jpg`。选择其中一种即可。每次调用都会单独推理并计量。

## Chat Completions

### 双图与结构化输出

使用 `client.chat.completions.create`。两个图片项按输入顺序发送。`response_format.type=json_schema` 时，把结构放在 `json_schema.schema` 中。普通文本回复可省略 `response_format`。

```python
import base64
import json
import os
from pathlib import Path

from openai import OpenAI

client = OpenAI(
    base_url=os.environ["MAAS_BASE_URL"].rstrip("/") + "/maas/v1",
    api_key=os.environ["MAAS_API_KEY"],
    max_retries=0,
)

def chat_image(path):
    data = base64.b64encode(Path(path).read_bytes()).decode("ascii")
    return {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + data}}

args = {
    "model": "Qwen4-35B-A3B-Lite-EDL",
    "messages": [{"role": "user", "content": [
        {"type": "text", "text": "按顺序描述两张图片。返回 JSON，字段为 first 和 second。"},
        chat_image("first.jpg"),
        chat_image("second.jpg"),
    ]}],
    "max_tokens": 512,
    "response_format": {
        "type": "json_schema",
        "json_schema": {
            "name": "pictures",
            "strict": True,
            "schema": {
                "type": "object",
                "properties": {"first": {"type": "string"}, "second": {"type": "string"}},
                "required": ["first", "second"],
                "additionalProperties": False,
            },
        },
    },
}
result = client.chat.completions.create(**args)
choice = result.choices[0]
if choice.finish_reason == "stop":
    print(json.loads(choice.message.content), result.usage)
else:
    print("输出未完成", choice.finish_reason)
```

### 流式读取

把上例从 `result =` 开始的部分换成下方代码。流式片段可能截断在半个 JSON 字段中，需拼接后再解析。用量分片的 `choices` 为空数组。

```python
parts, finish, usage = [], None, None
with client.chat.completions.create(
    **args, stream=True, stream_options={"include_usage": True}
) as stream:
    for chunk in stream:
        if chunk.usage is not None:
            usage = chunk.usage
        if chunk.choices:
            choice = chunk.choices[0]
            parts.append(choice.delta.content or "")
            finish = choice.finish_reason or finish
if finish == "stop":
    print(json.loads("".join(parts)), usage)
else:
    print("输出未完成", finish)
```

直接用 HTTP 时，按事件读取 `choices[0].delta.content`，并以 `data: [DONE]` 确认流结束。`finish_reason=length` 表示达到输出上限，不要把截断内容当成完整 JSON。遇到断流或错误先[按请求号或用量列表核对收据](README.md#用量与收据)，不要自动切换协议重发。

### Chat 参数

- `messages` 为 1–128 条消息，角色为 `system`、`user` 或 `assistant`，至少一条 `user`。纯文本可直接使用 `"content":"你好"`。数组中的内容项为 `text` 或 `image_url`，每条消息最多 128 项。
- 为兼容 OpenAI Chat Completions 的消息格式，两款模型的 Chat 都只允许在 `user` 消息中放图片。如果 `assistant` 历史消息需要带图，请改用 [Responses](#responses)，将图片作为 `input_image` 传入。
- `max_tokens` 或 `max_completion_tokens` 最多指定一个正整数，默认 512。实际可用空间见[单次请求的输出预算](#单次请求的输出预算)。`temperature` 为 0–2，`top_p` 大于 0 且不超过 1。思考固定关闭。`min_tokens` 仅适用于 [`Qwen3.5-9B-FP8-POA` 的 Chat](TEXT.md#请求参数)。
- `seed` 是可选的随机种子，取值为 0–2,147,483,647 的整数。流式和非流式均可在请求顶层传 `"seed": 42`。`0` 是有效种子，省略或传 `null` 时不指定种子。固定种子可提高输出一致性，但不保证逐字复现。
- `response_format` 可省略或使用 `{"type":"text"}`。只要求 JSON 对象时传 `{"type":"json_object"}` 并在提示词中要求 JSON。需要指定字段时使用上例的 `json_schema`。两种结构化输出的正文都是字符串，解析后仍应检查业务字段。
- `stream` 默认为 `false`。仅流式请求可传 `stream_options.include_usage`。非流式成功后用响应头 `X-Usage-ID` 查收据。两种协议均按输入和输出 token 计量，图片计入输入量。
- 两种接口共用[图片和 Schema 限制](#限制与错误)。[OpenAPI 示例](OPENAPI.md#按模型组选择请求示例)中有可直接提交的内嵌 PNG。

## Responses

### 多图与 JSON Schema

将两张本地 JPEG 命名为 `first.jpg` 和 `second.jpg`。示例把图片按顺序放进同一条消息，在文字中明确要求输出字段。PNG 使用 `data:image/png;base64,` 前缀。只需普通文本时，省略 `text` 参数即可。

```python
import base64
import json
import os
from pathlib import Path

from openai import OpenAI

client = OpenAI(
    base_url=os.environ["MAAS_BASE_URL"].rstrip("/") + "/maas/v1",
    api_key=os.environ["MAAS_API_KEY"],
    max_retries=0,
)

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
    "model": "Qwen4-35B-A3B-Lite-EDL",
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

### 请求参数

- `input` 可直接传字符串。附图时用消息数组，将 `input_text` 和 `input_image` 按顺序放入 `user` 或 `assistant` 的 `content`。`system` 和 `developer` 仅接受文本。
- 省略 `text` 时返回普通文本。只需 JSON 对象可用 `text={"format":{"type":"json_object"}}`，在提示词中说明所需字段。需要固定结构时用上例的 `json_schema`。`seed` 可选，SDK 用 `extra_body={"seed": 42}` 传入。思考模式固定关闭。
- 默认非流式。流式调用用 `client.responses.create(**args, stream=True)`。输出上限、并发和其他选项见[模型与额度](RESPONSES.md#模型与额度)和[参数表](RESPONSES.md#请求参数)。

### 响应与计量

- 非流式成功时，示例输出 `difference` 的值。直接使用 HTTP 时，从 `output` 的消息里拼接 `output_text`，见[响应示例](RESPONSES.md#快速开始)。
- 流式片段可能只有半个字段。收到 `response.completed` 后解析 `event.response.output_text`，不要再把终态全文追加到已展示的片段。见[流式示例](RESPONSES.md#流式生成)。
- 图片用量已计入输入 token（模型处理内容的计量单位），无需按张累加。遇到截断或断流，按[终态与收据](RESPONSES.md#用量截断与重试)处理。

## 限制与错误

**图片限制**　每次最多 60 张，支持内嵌 JPEG/PNG data URL。Chat 在 `image_url.url` 中填字符串，Responses 在 `image_url` 中直接填字符串。两者的 `detail` 均可省略或设为 `auto`。不支持远程地址和文件 ID。解码后的文件合计最多 10 MiB，整个 JSON 请求体最多 20 MiB。

**单张图片最多 600 万像素**（宽 × 高 ≤ 6,000,000）。Chat 和 Responses 逐张检查。任一张超限，MaaS 在派发前拒绝整次请求，返回 `413 IMAGE_PIXELS`，不产生用量收据。请缩小超限图片的宽高后再提交。例如 3000 × 2000 恰好达标，3840 × 2160 超限。仅降低 JPEG 质量不会改变像素数。多张图片仍需共用[单次请求的输出预算](#单次请求的输出预算)。

**Schema 限制**　名称由 1–64 个英文字母、数字、下划线或连字符组成。每个节点都要声明 `type`。支持对象属性与必填项、数组、枚举、数值范围和长度约束等子集，最多 64 KiB、12 层、512 个节点。不支持 `$ref`、正则和递归定义。详见[字段校验](../../maas_platform/responses_connector.py)。

超出请求大小限制时先缩小图片或拆分请求。返回 422 时检查图片来源、Schema 和思考开关。遇到 `429 SYNC_CAPACITY` 时降低并发。重试前按[同步推理的 429 和 503](README.md#同步推理的-429-和-503)确认请求尚未派发。
