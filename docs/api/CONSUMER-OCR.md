# 通用文字识别

[全部模型组](README.md#按模型组接入) · [接入与认证](README.md#接入信息) · [查询与取消](README.md#任务查询与取消) · [用量与收据](README.md#用量与收据)

## 支持的模型

`PP-OCRv4`（兼容名 `ocr.default`）识别单张 PNG 或 JPEG，返回文字和行级信息。按是否需要稍后取回结果选择一个入口。

| 需求 | 接口 | 成功时读取 |
|---|---|---|
| 直接取得文字 | [`POST /maas/v1/chat/completions`](#同步-chat) | 二次解析 `choices[0].message.content` |
| 直接提交图片，稍后查询 | [`POST /maas/v1/ocr`](#当前异步接口) | `id`、`state`、`error_code` |
| 引用上传文件或指定总期限 | [`POST /maas/v1/tasks`](#标准任务) | `id`、`status`、`error` |

## 快速开始

### 提交与查询

沿用[客户手册的环境变量](README.md#base-url)。将本地图片的完整 Base64 字符串放入 `IMAGE_BASE64`，为本次操作设置一个新的 `IDEMPOTENCY_KEY`。同一次操作重试时保持键和图片不变。

```bash
curl -sS -i "${MAAS_BASE_URL}/maas/v1/ocr" \
  -H "Authorization: Bearer ${MAAS_API_KEY}" \
  -H "Idempotency-Key: ${IDEMPOTENCY_KEY}" \
  -H "Content-Type: application/json" \
  --data-binary @- <<EOF
{"model":"PP-OCRv4","image_base64":"${IMAGE_BASE64}","return_boxes":true}
EOF
```

提交响应使用 `state` 和 `error_code`。将响应中的 `id` 赋给 `TASK_ID`。查询响应使用 `status` 和 `error`，成功后读取 `result.lines`。

```bash
curl -sS -H "Authorization: Bearer ${MAAS_API_KEY}" "${MAAS_BASE_URL}/maas/v1/tasks/${TASK_ID}"
```

- 图片可用裸 Base64 或带媒体类型的 data URL。传 `image_url` 时使用公开 HTTP(S) 地址，限 80/443 端口，不允许重定向、私网或需鉴权的下载。
- PNG/JPEG 文件默认最多 10 MiB、单张不超过 2,000 万像素，完整 JSON 请求体上限默认 20 MiB。
- 计量查询使用 `GET /maas/v1/tasks/{ident}/usage`。见[错误处理](README.md#错误格式与处理)与[用量查询](README.md#用量与收据)。

<a name="pp-ocrv4-异步快捷入口"></a>

## 当前异步接口

`POST /maas/v1/ocr` 仅受理 `PP-OCRv4`（兼容名 `ocr.default`）。顶层必传 `model`，并在 `image_base64` 和 `image_url` 中选一个。服务把图片字段放入 `input.image`，复用标准任务的提交逻辑。快捷入口的任务总期限固定为 120 秒。`max_attempts` 默认 2 次，可设为 1–3 次，包含首次尝试。

幂等键用于让服务识别同一笔任务的重试。快捷入口按顺序查找 `Idempotency-Key`、`X-Request-ID`、请求体 `request_id`。三个来源均缺失时每次生成新键，重复提交会创建新任务。选中的备用 ID 可能按原值保存为任务幂等键，超过 128 字符时使用 SHA-256 映射。禁止在这些标识中写入凭据、用户信息或订单明文。不同任务不要共用固定的 `X-Request-ID`。当它充当备用键时，相同内容可能复用旧任务，不同内容可能返回 409。需要安全重试时，首次提交前保存独立的 `Idempotency-Key`，重试同一任务时复用该键。标准任务入口仍要求 `Idempotency-Key` 请求头。

新任务返回 HTTP 202，幂等复用返回 HTTP 200，两者都返回任务对象和指向 `GET /maas/v1/tasks/{ident}` 的 `Location`。等价的标准任务请求与快捷入口共享项目内幂等空间。

轮询 `Location` 时可传 `include_result=false`，只用 `status` 判断任务是否到达终态。收到 `SUCCEEDED` 后再看 `result_artifact.status`。为 `AVAILABLE` 时可尝试下载，为 `EXPIRED` 或 `DELETED` 时提示结果已过期或已清理。摘要为 `null` 或状态为 `METADATA_UNAVAILABLE` 时，可稍后查询同一任务。用量可按任务 ID 单独查询。 [Python 轮询与下载示例](../handbooks/USER.md#python-轮询与下载示例)

排障时请保存每次响应头里的 `X-Request-ID` 和返回的任务 `id`，并由调用方保留它们与客户自填编号的对应关系。服务端为每次请求生成新编号，同一任务的多次提交可以有不同的响应请求号。E18 启用后，MaaS 诊断日志只用服务端请求号关联任务，不记录客户填写的编号。重试时继续使用首次提交的幂等键。

`language` 沿用提示语义。它和请求体 `request_id` 均不参与转换后任务的指纹。`return_boxes` 默认保留坐标。传 `false` 时映射为 `parameters.return_boxes: false`，下载结果中的 `outputs.lines` 省略 `box`。用同一幂等键更改该选项会返回 409。旧 `POST /ocr` 已退役。同步调用使用 `POST /maas/v1/chat/completions`。 [现行 API 契约](OPENAPI.md)

## 标准任务

使用 [`POST /maas/v1/tasks` 的完整示例](README.md#post-maasv1tasks)。`input.image` 中的 `artifact_id`、`image_base64` 和 `image_url` 三选一。`parameters.return_boxes` 默认 `true`。标准入口必须提供 `Idempotency-Key`，默认总期限 120 秒，可用 `timeout_seconds` 调整。

## 同步 Chat

通过 `POST /maas/v1/chat/completions` 发起同步 Chat OCR 请求，使用已登记的 Bearer 凭据。

将 `<BASE64_IMAGE>` 替换为本地 PNG 的完整 Base64 字符串。

```json
{
  "model": "PP-OCRv4",
  "stream": false,
  "messages": [
    {"role": "user", "content": [
      {"type": "image_url", "image_url": {"url": "data:image/png;base64,<BASE64_IMAGE>"}}
    ]}
  ]
}
```

`stream` 只能为 `false` 或省略。`messages` 中只传一张内嵌图片。JPEG 使用 `data:image/jpeg;base64,...`。此处的 `image_url.url` 不接受远程地址。需要顶层 `image_base64`、`image_url`、`language` 或 `return_boxes` 时用[异步快捷入口](#当前异步接口)。需要提示词时用[单图信息提取](EXTRACTION.md)。

成功响应示例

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

同步 Chat OCR 透传上游 JSON。收到 HTTP 200 后，先检查 `choices` 是非空数组、首项含 `message`，且 `message.content` 是字符串。再解析这个字符串，检查其中的 `lines` 数组。字段缺失时不能当作识别出零行文字。网关可能将响应中的 `model` 改为上游路由名。

同步调用没有任务 ID、结果下载 ID 或幂等保证。超时或断连时，后台可能已经执行，请先[核对收据](README.md#用量列表分页与对账)。执行上限取模型预算与 120 秒中的较小值。

若模型当前仅有一个有效并发名额，执行前还可等待空位（默认最多 3 秒）。仍无空位时返回 `429 SYNC_CAPACITY`。模型刚启动时，即使详情已可查，也可能因执行额度尚未更新而直接返回 `503 CAPACITY_UNAVAILABLE`。两种情况均未派发，按[同步重试规则](README.md#同步推理的-429-和-503)处理。

## 结果字段

同步响应二次解析后，或异步结果文件的 `outputs` 中可见以下字段。

```json
{
  "text": "示例文字",
  "lines": [{"box": [[0,0],[100,0],[100,20],[0,20]], "text": "示例文字", "score": 0.98}],
  "elapsed_ms": 120.0,
  "node": "GPU-node-identifier"
}
```

| 字段 | 含义 |
|---|---|
| `text`、`lines` | 全部文字与逐行结果。无文字时，`lines` 可以是空数组 |
| `lines[].score`、`lines[].box` | 置信度范围 0–1，坐标标识行的位置。置信度不能保证识别正确。异步请求可关闭坐标输出 |
| `node` | 后端节点标识，客户无法用它指定执行节点 |
| `elapsed_ms` | 后端测量的识别耗时，不含任务排队时间，不能据此计算计费时长 |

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

## 计量

按成功识别的图片数 `successful_images` 计量，模型不报告 token（模型处理内容的计量单位），收据中 `tokens.status=unavailable`。同步收据用响应头 `X-Usage-ID` 查询，异步收据用任务 ID 查询。见[用量与收据](README.md#用量与收据)。

[旧同步协议存档](https://github.com/WTaoGitHub/cybercafe-maas/blob/c5da93315af639f954d25420f0cf2e0fb489ec39/docs/api/CONSUMER-OCR.md#切换前的同步契约历史)只供查询迁移前行为。
