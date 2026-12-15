# PP-OCRv4 异步快捷入口

## 当前异步接口

新版 `POST /maas/v1/ocr` 仅受理标准 OCR 驱动（`PP-OCRv4` / `ocr.default`），要求顶层传 `model`，并在 `image_base64` 和 `image_url` 中选一个，并接受可选的 `Idempotency-Key` 请求头。服务把图片字段放入 `input.image`，调用 `POST /maas/v1/tasks` 使用的同一提交逻辑。`OvisOCR3` 请直接使用 `POST /maas/v1/tasks`。快捷入口的任务总期限为 120 秒。`max_attempts` 沿用异步任务的通用规则，默认 2 次，可设为 1–3 次，包含首次尝试。

依次使用 `Idempotency-Key`、`X-Request-ID`、请求体 `request_id`。三个来源均缺失时每次生成新键，重复提交会创建新任务。超过 128 字符的备用 ID 使用 SHA-256 映射。需要安全重试时，调用方应在首次提交前保存自己的键，并在重试时复用。标准任务入口仍要求此请求头。

新任务返回 HTTP 202，幂等复用返回 HTTP 200，两者都返回任务对象和指向 `GET /maas/v1/tasks/{ident}` 的 `Location`。等价的标准任务请求与快捷入口共享项目内幂等空间。

轮询 `Location` 时可传 `include_result=false`，只用 `status` 判断任务是否到达终态。收到 `SUCCEEDED` 后再看 `result_artifact.status`。为 `AVAILABLE` 时可尝试下载，为 `EXPIRED` 或 `DELETED` 时提示结果已过期或已清理。摘要为 `null` 或状态为 `METADATA_UNAVAILABLE` 时，可稍后查询同一任务。用量可按任务 ID 单独查询。 [Python 轮询与下载示例](../handbooks/USER.md#python-轮询与下载示例)

`language` 沿用提示语义，`request_id` 也用于日志关联，两者均不参与转换后任务的指纹。`return_boxes` 默认保留坐标。传 `false` 时映射为 `parameters.return_boxes: false`，下载结果中的 `outputs.lines` 省略 `box`。用同一幂等键更改该选项会返回 409。旧 `POST /ocr` 已退役。同步调用使用 `POST /maas/v1/chat/completions`。 [现行 API 契约](OPENAPI.md)

## 提交与查询

沿用[客户手册的环境变量](README.md#11-base-url)。将本地图片的完整 Base64 字符串放入 `IMAGE_BASE64`，为本次操作设置一个新的 `IDEMPOTENCY_KEY`。同一次操作重试时保持键和图片不变。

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
- 计量查询使用 `GET /maas/v1/tasks/{ident}/usage`。见[错误处理](README.md#10-错误格式与处理)与[用量查询](README.md#11-用量与收据)。

[旧同步协议存档](https://github.com/WTaoGitHub/cybercafe-maas/blob/c5da93315af639f954d25420f0cf2e0fb489ec39/docs/api/CONSUMER-OCR.md#切换前的同步契约历史)只供查询迁移前行为。
