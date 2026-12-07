# OpenAPI / Swagger接口文档

批量下线 VPC 前，可用运维接口查询在途数、分档降低派发上限并排空。测试环境已于 2026-11-30 发布。[运维 API 手册](DISPATCH-LIMITS.md) · [独立 OpenAPI 3.1](dispatch-limits.openapi.yaml)

> **当前接口契约**。同步推荐 `POST /maas/v1/chat/completions`（保留兼容别名 `POST /gpustack/v1/chat/completions`）。`POST /maas/v1/ocr` 用于异步提交，可选传入 `Idempotency-Key`，返回 202 或幂等复用 200。旧 `POST /ocr` 已退役。 [消费者接口](CONSUMER-OCR.md)

> **现网已发布**：12 个客户操作均已部署，新图片字段、远程 URL、OvisOCR3、Unlimited-OCR-2 与计量查询已完成验收。`PP-OCRv4` 的 `tokens` 为 `null`/`unavailable`；Responses 中的脱敏历史示例 ID 不可直接复用。

2026-12-07 更新。两种格式均为 OpenAPI **3.1.0**，可导入支持 3.1 的 Swagger Editor 或 Swagger UI。 [openapi.yaml](openapi.yaml) · [openapi.json](openapi.json)

覆盖全部 12 个已实现客户操作：`POST /maas/v1/ocr`、`POST /maas/v1/chat/completions`（推荐）、`POST /gpustack/v1/chat/completions`（兼容别名）、上传/下载 artifact、创建/查询/取消任务、模型列表 `GET /maas/v1/models`、模型 capabilities 和两个计量查询。每个操作均通过 `components` 复用标准错误响应、请求头与路径/查询参数，共用 Bearer 鉴权，项目身份由管理员绑定决定。

## 阅读与使用

1. 导入 `openapi.yaml` 或 `openapi.json`；选择 HTTP 或 HTTPS 服务器，替换 host/port 为运维提供的可达入口。
2. 在 Authorize 中输入已登记推理 key，不能使用管理 key 代替。不把真实 key 保存进文档。
3. 同步推荐使用 `POST /maas/v1/chat/completions`（兼容别名 `/gpustack/v1/chat/completions`）并在 `messages` 中提供图片。异步可调用 `/maas/v1/ocr`，也可通过 `/maas/v1/tasks` 提交 `PP-OCRv4`、`OvisOCR3` 或 `Unlimited-OCR-2` 任务、查询并下载结果。
4. “Try it out”需要浏览器能访问目标地址、证书受信且跨域策略允许。当前入口未配置通用CORS，浏览器调用失败不等于curl不可用；本次不改变CORS、监听或服务器路由。实际调用可按[API手册](README.md)使用curl/Python。

OpenAPI 文件供离线导入。客户模型列表使用 `GET /maas/v1/models`，文档任务沿用统一 MaaS 客户入口。

**未实现的 Batch 提案与运维接口已剥离出正式客户契约。** `openapi.yaml` 和 `openapi.json` 仅包含当前已上线的 12 个客户接口；尚未实现的 E2 Batch 批处理提案独立保留在 [batch.openapi.yaml](batch.openapi.yaml)，运维接口见各自的独立 OpenAPI 文件。 [E2 #3](https://github.com/WTaoGitHub/cybercafe-maas/issues/3) · [派发上限](dispatch-limits.openapi.yaml) · [调节器](replica-regulator.openapi.yaml)

capabilities当前实际返回`execution_modes: ["async"]`，独立同步接口另有提供；此差异如实记录。能力查询不是真实GPU健康检查。错误可能来自代理并返回HTML，调用方需检查HTTP状态和Content-Type；模型输出及运行预算的可配置值以实际环境为准。在单槽双模式模型上，同步请求会在执行预算之外先等待下一个空位（默认最多3秒）再决定是否返回可重试的 `429 SYNC_CAPACITY`；错误码和响应格式保持不变。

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

Responses真实示例数据取自[本轮验收](examples/real-responses-20261102.json)，生成器会将其内嵌到YAML/JSON，无外部$ref依赖；节点已脱敏，不包含APIKey或连接地址。默认请求白图与真实响应的自建文字测试图不同。

## OpenAPI Preview空白问题修复（2026-11-02）

本机OpenAPI Preview 2.3.2使用json-schema-ref-parser的bundle处理文档。capabilities的真实响应示例含独立JSON Schema的`$defs`及`#/$defs/...`；插件把实例数据中的引用也按OpenAPI根解析，报`MissingPointerError: Token "$defs" does not exist`，未把spec发送到渲染面板。此前标准OpenAPI校验通过，并不能排除此预览兼容性问题。

现在仅对OpenAPI中的capabilities显示示例，把嵌入schema的局部引用等价内联，保留约束；服务器实际响应及examples/real-responses-20261102.json原始脱敏集合不变。其他OpenAPI组件引用保持规范格式。不改服务、不降级OpenAPI版本、不需要更换插件。

生成后除标准校验外，可用插件自带解析器复验：

```bash
node scripts/api/check_preview_bundle.cjs /absolute/path/to/plugin/node_modules/@apidevtools/json-schema-ref-parser
```

检查YAML/JSON均能bundle及JSON序列化，对应插件发送给界面的流程。本次已使用本机插件依赖实际通过；不将该检查混称为VSCode界面截图验收。修改文件后请关闭旧预览，重新打开openapi.yaml并执行OpenAPI Preview。
