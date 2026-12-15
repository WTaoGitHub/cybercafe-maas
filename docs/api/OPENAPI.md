# OpenAPI / Swagger 接口文档

批量下线 VPC 前，可用运维接口查询在途数、分档降低派发上限并排空。测试环境已于 2026-11-30 发布。[运维 API 手册](DISPATCH-LIMITS.md) · [独立 OpenAPI 3.1](dispatch-limits.openapi.yaml)

本文于 2026-12-15 更新，对应 `info.version` 为 `2026-12-15` 的客户规范。两种格式均为 OpenAPI **3.1.0**，可导入支持 3.1 的 Swagger Editor 或 Swagger UI。 [openapi.yaml](openapi.yaml) · [openapi.json](openapi.json)

规范覆盖 12 个客户操作，均使用 Bearer 推理 Key 鉴权。管理员在服务端将 Key 绑定到 `project`，任务、文件、幂等键空间和用量收据均按项目隔离。

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| POST | `/maas/v1/ocr` | 异步提交 PP-OCRv4 单图任务，固定总期限 120 秒。`Idempotency-Key` 可选，新任务返回 `202`，幂等复用返回 `200`。 |
| POST | `/maas/v1/chat/completions` | 同步文本 Chat 或单图 OCR，纯文本支持流式响应。 |
| POST | `/maas/v1/responses` | [三款 Qwen 的无状态推理](README.md#34-responses)，支持流式、非流式及两款 Qwen4 多图和 JSON Schema。 |
| POST | `/maas/v1/artifacts` | 上传文件原始字节，取得文件 ID。 |
| GET | `/maas/v1/artifacts/{ident}` | 下载输入文件或任务结果。 |
| POST | `/maas/v1/tasks` | 使用 `Idempotency-Key` 提交异步任务。 |
| GET | `/maas/v1/tasks/{ident}` | 查询任务状态、结果和用量。 |
| POST | `/maas/v1/tasks/{ident}/cancel` | 取消任务或请求取消。 |
| GET | `/maas/v1/models` | 查询当前凭据可见的模型。 |
| GET | `/maas/v1/usages` | 按入账时间分页查询最终用量收据。 |
| GET | `/maas/v1/usages/{ident}` | 按收据 ID 查询最终用量，支持同步响应头中的 `X-Usage-ID`。 |
| GET | `/maas/v1/tasks/{ident}/usage` | 按任务 ID 查询最终用量收据。 |

## 阅读与使用

1. 导入 `openapi.yaml` 或 `openapi.json`；选择 HTTP 或 HTTPS 服务器，替换 host/port 为运维提供的可达入口。
2. 在 Authorize 中输入已登记推理 key，不能使用管理 key 代替。不把真实 key 保存进文档。
3. 同步调用中，`qwen3.5-9b-fp8` 使用纯文本消息，PP-OCRv4 使用单图消息。异步可通过 `/maas/v1/ocr` 提交 PP-OCRv4，也可通过 `/maas/v1/tasks` 提交 PP-OCRv4、OvisOCR3 或 Unlimited-OCR-2。 [消费者接口](CONSUMER-OCR.md)
4. “Try it out”要求浏览器能访问目标地址、信任证书且跨域策略允许。当前入口未配置通用 CORS，遇到浏览器跨域拦截时可使用 curl 或 Python。 [API 手册](README.md)

OpenAPI 文件可离线导入。旧 `POST /ocr` 已退役。

**E2 Batch 批处理尚未实现，仅作参考。** 批处理草案与运维接口各有独立的 OpenAPI 文件。 [批处理草案](batch.openapi.yaml) · [E2 #3](https://github.com/WTaoGitHub/cybercafe-maas/issues/3) · [派发上限](dispatch-limits.openapi.yaml) · [调节器](replica-regulator.openapi.yaml)

模型列表用于发现当前凭据可见的模型。GPU 推理可用性通过实际请求验证。错误可能来自代理并返回HTML，调用方需检查HTTP状态和Content-Type；模型输出及运行预算的可配置值以实际环境为准。在单槽双模式模型上，同步请求会在执行预算之外先等待下一个空位（默认最多3秒）再决定是否返回可重试的 `429 SYNC_CAPACITY`；错误码和响应格式保持不变。

## 文本 Chat 流式响应

纯文本请求设置 `stream: true` 时，返回 `text/event-stream`。SSE（Server-Sent Events）让服务端通过同一连接逐段发送生成结果。客户端从各段的 `choices[0].delta.content` 读取增量文本，以 `data: [DONE]` 确认正常结束。设置 `stream_options.include_usage: true` 可在结束标记前收到上游 token 用量分片。MaaS 确认上游结束并写入成功用量后才发送 `[DONE]`。文本请求省略 `stream` 时返回 JSON，PP-OCRv4 单图请求使用 `stream: false`。 [流式调用说明](README.md#流式响应)

## 用量查询

三个专用用量接口均返回完整的最终收据。分页查询可用 `start_time` 和 `end_time` 指定含起点、不含终点的入账时间窗口，并按 `source_type`（`task` 或 `sync`）及 `model` 筛选。翻页时将上一页的 `next_cursor` 原样传给 `cursor`，并保持筛选条件不变。同步调用断连后，可通过分页接口按时间窗口核对已入账的收据。

仅任务详情 `GET /maas/v1/tasks/{ident}` 支持 `usage_type` 筛选（`images`、`pages` 或 `tokens`）。省略时返回完整的最终收据，尚无最终收据时 `usage` 为 `null`。文本 Chat 收据只计 token，PP-OCRv4 的 token 用量状态为 `unavailable`。

## 生成和校验

- 使用项目Python：`.venv-maas/bin/python scripts/api/export_openapi.py`，从当前Pydantic模型导出并补充客户接口语义；不连接数据库或服务器，不改变部署。
- `scripts/api/validate_openapi.py`需要`openapi-spec-validator`和`pyyaml`，用于OpenAPI标准校验并核对当前API路由、入口白名单及操作描述。可在独立工具环境安装，避免改变业务依赖。
- 运行校验器时添加`--write-yaml`可从JSON刷新等价YAML；默认校验两种格式内容一致。

当前文档依据客户路由、入口白名单和已记录的发布结果。 [Unlimited-OCR-2 空白页上线验收](../../results/unlimited-ocr-2/20261207-production-blank-page-alignment/REPORT.md)

## VSCode插件生成curl的注意事项（2026-11-02）

Idempotency-Key已提供非空演示值：每个新操作应替换为新UUID，同次重试保持原值及原请求。artifactReference中的art_REPLACE_WITH_UPLOADED_ID须替换为真实上传ID；inlineBase64为另一可选示例，已部署。Server的localhost不是跨容器地址，请配置实际可达host。

Bearer认证在Authorize或插件的认证配置中填写，生成后检查Authorization头；OpenAPI不会保存真实key，也不能保证所有插件自动附带认证。Accept含text/html源于入口错误媒体类型，不代表业务成功响应是HTML；保留该事实而非删除错误定义来美化curl。支持x-codeSamples的工具另可展示手写curl示例，部分VSCode插件可能忽略该扩展。

手写任务curl示例直接使用`--data`内嵌JSON，不依赖task.json等额外文件。仍须设置Base URL及凭据、替换真实artifact ID，并在同次重试时保持幂等键及JSON不变。

异步远程URL输入及remoteImageUrl对应curl已部署。409可能表示IDEMPOTENCY_IN_PROGRESS（稍后同键同body再提交）或IDEMPOTENCY_CONFLICT（请求不一致）；下载在202前完成且有独立容量限制。现网支持artifact_id/image_base64/image_url，兼容旧别名。

部分响应示例来自已脱敏的历史验收，生成器将它们内嵌到 YAML 和 JSON 中。历史示例 ID 不可直接复用。 [验收样本](examples/real-responses-20261102.json)

## OpenAPI Preview空白问题修复（2026-11-02）

本机OpenAPI Preview 2.3.2使用json-schema-ref-parser的bundle处理文档。capabilities的真实响应示例含独立JSON Schema的`$defs`及`#/$defs/...`；插件把实例数据中的引用也按OpenAPI根解析，报`MissingPointerError: Token "$defs" does not exist`，未把spec发送到渲染面板。此前标准OpenAPI校验通过，并不能排除此预览兼容性问题。

当时对 capabilities 显示示例内联了嵌入 schema 的局部引用。接口退役后，公开规范随之移除了该示例。 [原始脱敏记录](examples/real-responses-20261102.json)

生成后除标准校验外，可用插件自带解析器复验：

```bash
node scripts/api/check_preview_bundle.cjs /absolute/path/to/plugin/node_modules/@apidevtools/json-schema-ref-parser
```

该脚本检查 YAML 和 JSON 能否打包并序列化，对应插件将规范发送给预览界面的步骤。修改文件后请关闭旧预览，重新打开 `openapi.yaml` 并执行 OpenAPI Preview。
