# 多模态生成

[全部模型组](README.md#按模型组接入) · [接入与认证](README.md#接入信息) · [Responses 参数](RESPONSES.md#请求参数) · [用量与收据](README.md#用量与收据)

## 支持的模型

通过 `POST /maas/v1/responses` 发送文字、一张或多张图片。两款模型共用下面的代码，可将 `model` 替换为表中任一已授权名称。需要按页解析 PDF 时用[文档解析](DOCUMENT.md)。

| `model` | 输入 | 输出 |
|---|---|---|
| `qwen4-35b-a3b-ud-q4-k-xl` | 文本、JPEG、PNG | 文本或 JSON，可流式 |
| `qwen4-35b-a3b-ud-iq4-xs` | 文本、JPEG、PNG | 文本或 JSON，可流式 |

## 快速开始

设置 [MaaS 环境变量](README.md#base-url)，安装支持 Responses 的 OpenAI Python SDK（示例使用 `openai==2.54.0`）。JSON Schema 用来声明返回对象必须包含哪些字段及其类型，方便程序读取。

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

## 请求参数

- `input` 可直接传字符串。附图时用消息数组，将 `input_text` 和 `input_image` 按顺序放入 `content`。一张图只需保留一个图片项并调整提示词。
- `text.format` 约束输出结构。省略时返回普通文本。`seed` 可选，SDK 用 `extra_body={"seed": 42}` 传入。思考模式固定关闭。
- 默认非流式。流式调用用 `client.responses.create(**args, stream=True)`。输出上限、并发和其他选项见[模型与额度](RESPONSES.md#模型与额度)和[参数表](RESPONSES.md#请求参数)。

## 响应与计量

- 非流式成功时，示例输出 `difference` 的值。直接使用 HTTP 时，从 `output` 的消息里拼接 `output_text`，见[响应示例](RESPONSES.md#快速开始)。
- 流式片段可能只有半个字段。收到 `response.completed` 后解析 `event.response.output_text`，不要再把终态全文追加到已展示的片段。见[流式示例](RESPONSES.md#流式生成)。
- 图片用量已计入输入 token（模型处理内容的计量单位），无需按张累加。遇到截断或断流，按[终态与收据](RESPONSES.md#用量截断与重试)处理。

## 限制与错误

**图片限制**　每次最多 60 张，支持内嵌 JPEG/PNG data URL。`image_url` 直接填字符串，`detail` 可省略或设为 `auto`。不支持远程地址和文件 ID。每张最多 2,000 万像素，解码后的文件合计最多 10 MiB，整个 JSON 请求体最多 20 MiB。

**Schema 限制**　名称由 1–64 个英文字母、数字、下划线或连字符组成。每个节点都要声明 `type`。支持对象属性与必填项、数组、枚举、数值范围和长度约束等子集，最多 64 KiB、12 层、512 个节点。不支持 `$ref`、正则和递归定义。详见[字段校验](../../maas_platform/responses_connector.py)。

超出请求大小限制时先缩小图片或拆分请求。返回 422 时检查图片来源、Schema 和思考开关。两款模型的并发额度各自计算，遇到 `429 SYNC_CAPACITY` 时降低并发并退避。
