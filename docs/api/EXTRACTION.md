# 单图信息提取

[全部模型组](README.md#按模型组接入) · [接入与认证](README.md#接入信息) · [查询与取消](README.md#任务查询与取消) · [用量与收据](README.md#用量与收据)

## 支持的模型

`OvisOCR3`（兼容名 `ocr.ovisocr3`）通过 `POST /maas/v1/tasks` 接收一张图片和可选提示词。需要按提示词提取字段时使用本组。需要每行的坐标时请用[通用文字识别](CONSUMER-OCR.md)。

## 快速开始

将发票图片的完整 Base64 字符串存入 `IMAGE_BASE64`，例如 `IMAGE_BASE64=$(base64 < invoice.png | tr -d '\n')`。按[接入说明](README.md#base-url)设置环境变量。首次提交前生成并保存 `IDEMPOTENCY_KEY`，例如用 `uuidgen` 生成。重试同一笔任务时复用原键和请求体，新任务换新键。

```bash
curl -sS -i "${MAAS_BASE_URL}/maas/v1/tasks" \
  -H "Authorization: Bearer ${MAAS_API_KEY}" \
  -H "Idempotency-Key: ${IDEMPOTENCY_KEY}" \
  -H "Content-Type: application/json" \
  --data-binary @- <<EOF
{
  "model": "OvisOCR3",
  "input": {
    "image": { "image_base64": "${IMAGE_BASE64}" },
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
EOF
```

把响应中的 `id` 赋给 `TASK_ID`。用下方请求[查询任务](README.md#get-maasv1tasksident)，收到 `SUCCEEDED`、`FAILED` 或 `CANCELLED` 即停止轮询。成功时读取 `result`。如果结果为空，检查 `error` 和 `result_artifact.status`，文件可能已过期。

```bash
curl -sS -H "Authorization: Bearer ${MAAS_API_KEY}" "${MAAS_BASE_URL}/maas/v1/tasks/${TASK_ID}"
```

## 请求参数

| 字段 | 说明 |
|---|---|
| `input.image` | `artifact_id`、`image_base64`、`image_url` 三选一。仅 PNG/JPEG，见[文件限制](README.md#限制保留与失败语义) |
| `input.prompt` | 可选，1–8,000 字符，不允许纯空白。省略时执行默认纯文本识别 |
| `parameters.max_tokens` | 1–8,192 的整数，默认 4,096。限制生成长度，token 是模型处理内容的计量单位 |
| `parameters.temperature` | 0–1，默认 0 |
| `parameters.response_format` | 普通文本 `{"type":"text"}`、JSON 对象 `{"type":"json_object"}` 或下方的 JSON Schema。思考模式固定关闭 |
| `timeout_seconds`、`max_attempts` | 默认 120 秒和 2 次，见[公共提交规则](README.md#异步任务提交) |

如需指定输出字段，用下方对象替换 `parameters.response_format`，并让提示词要求返回发票号码。`json_schema` 序列化后最多 16,384 字节。

```json
{
  "type": "json_schema",
  "json_schema": {
    "name": "invoice",
    "schema": {
      "type": "object",
      "properties": {"number": {"type": "string"}},
      "required": ["number"],
      "additionalProperties": false
    },
    "strict": true
  }
}
```

## 响应与计量

任务详情读取 `result.text`，下载结果文件读取 `outputs.text`。即便指定 JSON 输出，`text` 仍是字符串。以下是指定发票号码时的结果节选。

```json
{"result":{"text":"{\"number\":\"INV-001\"}"}}
```

Python 用 `json.loads(task["result"]["text"])["number"]` 取得号码，再校验业务字段。

收据中的 `model` 为 `ocr.ovisocr3`，包含 `successful_images` 和 token 用量。图片和提示词都计入输入 token。提示词与输出长度会影响每张图片的用量，可按 token 结算或限制输出长度。只取一项时在[任务详情](README.md#按计量类型查询仅任务详情)加 `usage_type=images` 或 `usage_type=tokens`。

## 限制与错误

本组只支持标准异步任务。字段未声明或传入 `enable_thinking` 会返回 422。输出截断（`finish_reason=length`）时任务失败，不产生成功收据。可缩短要求的输出或在允许范围内提高 `max_tokens`，再用新键提交。
