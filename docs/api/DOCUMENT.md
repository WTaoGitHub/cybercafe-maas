# 文档解析

[全部模型组](README.md#按模型组接入) · [接入与认证](README.md#接入信息) · [查询与取消](README.md#任务查询与取消) · [用量与收据](README.md#用量与收据)

## 支持的模型

`Unlimited-OCR-2`（兼容名 `document.unlimited-ocr-2`）通过 `POST /maas/v1/tasks` 接收 PDF 或单张 PNG/JPEG。返回按页排列的版面块和整份 Markdown。需要按提示词提取单张图片中的字段时用[单图信息提取](EXTRACTION.md)。

## 快速开始

先按[接入说明](README.md#base-url)设置环境变量，上传本地文件 `report.pdf`。文件上传只返回文件信息，下一步才会创建任务。

```bash
curl -sS "${MAAS_BASE_URL}/maas/v1/artifacts" \
  -H "Authorization: Bearer ${MAAS_API_KEY}" \
  -H "Content-Type: application/pdf" \
  --data-binary @report.pdf
```

将上传响应的 `id` 赋给 `ARTIFACT_ID`。首次提交前生成并保存 `IDEMPOTENCY_KEY`，例如用 `uuidgen` 生成。重试同一笔任务时复用原键和请求体，新任务换新键。

```bash
curl -sS -i "${MAAS_BASE_URL}/maas/v1/tasks" \
  -H "Authorization: Bearer ${MAAS_API_KEY}" \
  -H "Idempotency-Key: ${IDEMPOTENCY_KEY}" \
  -H "Content-Type: application/json" \
  --data-binary @- <<EOF
{
  "model": "Unlimited-OCR-2",
  "input": {"document": {"artifact_id": "${ARTIFACT_ID}"}},
  "parameters": {"dpi": 150},
  "timeout_seconds": 900,
  "max_attempts": 2
}
EOF
```

把响应中的 `id` 赋给 `TASK_ID`。用下方请求[查询任务](README.md#get-maasv1tasksident)，收到 `SUCCEEDED`、`FAILED` 或 `CANCELLED` 即停止轮询。成功时读取 `result`。如果结果为空，检查 `error` 和 `result_artifact.status`，文件可能已过期。

```bash
curl -sS -H "Authorization: Bearer ${MAAS_API_KEY}" "${MAAS_BASE_URL}/maas/v1/tasks/${TASK_ID}"
```

## 请求参数

`input.document` 中只填一项。整个 JSON 请求体默认最多 20 MiB，包含 Base64 编码开销。

| 来源 | 字段 | PDF 上限 | PNG/JPEG 上限 |
|---|---|---:|---:|
| 同项目已上传的有效文件 | `artifact_id` | 90 MiB | 10 MiB |
| 裸 Base64 或 data URL | `document_base64` | 10 MiB | 10 MiB |
| 公开 HTTP(S) 文件地址 | `document_url` | 90 MiB | 10 MiB |

- 仅支持无加密、1–10 页的 PDF。`parameters.dpi` 控制 PDF 渲染分辨率，允许 150（默认）或 200。图片保留原始像素，无需传 `dpi`。
- `timeout_seconds` 默认 900 秒，包含排队、执行、重试和结果保存。每次尝试最多 600 秒，且受剩余时间限制。`max_attempts` 默认 2 次。见[公共提交规则](README.md#异步任务提交)。

## 响应与计量

以下是任务详情节选。下载[结果文件](README.md#get-maasv1artifactsident)时将 `result` 换成 `outputs`。

```json
{
  "result": {
    "schema_version": "unlimited-ocr-2.document.v1",
    "page_count": 1,
    "pages": [{"number": 1, "blocks": [], "markdown": ""}],
    "markdown": ""
  }
}
```

- 整份阅读取 `result.markdown`。逐页处理取 `result.pages`，页码从 1 开始，纯白页保留原位置，如上例。`raw_output` 的页标记可能偏移，不用于定位。
- 每页的 `blocks` 包含版面块，`bbox` 为渲染页上归一化到 0–1,000 的坐标或 `null`。结果无行级置信度和裁剪图片，图片占位为 `[image omitted]`。展示 Markdown 或表格 HTML 前应过滤不安全内容。
- 收据统计 `successful_pages` 和上游报告的文档 token（模型处理内容的计量单位）。只看页数时用[任务详情](README.md#按计量类型查询仅任务详情)的 `usage_type=pages`，只看用量时用 `usage_type=tokens`。失败或取消没有成功收据。

## 限制与错误

- `document_url` 下载限时 10 秒，超时不会创建任务。源站较慢时先上传文件。遇到 413 先核对来源和大小，超过 10 MiB 的 PDF 请勿内嵌。
- PDF 渲染后每页最多 1,000 万像素，整份最多 2,177 万像素。若超限，可将 200 DPI 调回 150 或拆分文档。单张 PNG/JPEG 最多 2,000 万像素。
- 无法确认空白页位置时任务返回 `OUTPUT_INVALID`。更多限制见[文档输入与结果说明](../../deploy/maas/DOCUMENT-OCR.md)。
