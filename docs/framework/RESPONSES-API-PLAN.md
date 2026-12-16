# MaaS Responses API 接入计划

**2026-12-16 试点调整**　[按 #136 的测试范围](https://github.com/WTaoGitHub/cybercafe-maas/issues/136#issuecomment-7758992593)，IQ4_XS 暂时不在 MaaS 的 `GET /maas/v1/models`、客户指南及 OpenAPI 中列出。已授权的测试调用仍可在 `POST /maas/v1/responses` 中显式指定完整模型名。该规则只影响展示，不改变授权、容量、恢复探针或历史收据。下文保留原试点记录。

2026-12-15 · [#136](https://github.com/WTaoGitHub/cybercafe-maas/issues/136) · **[GPUStack 原生预检 42/42 通过](../../results/responses-20261215/README.md)，[MaaS 已向现有试点凭据发布](../../results/responses-20261215/MAAS.md)**。客户端沿用 [MaaS 的模型列表和 Bearer 凭据](../api/README.md)，将 OpenAI SDK 的 `base_url` 设为 `<MaaS 入口>/maas/v1`，调用 `client.responses.create(...)`。对外路径为 `POST /maas/v1/responses`，对应 [OpenAI 创建接口](https://developers.openai.com/api/reference/resources/responses/methods/create/) 的 `POST /v1/responses`。以下为试点能力。

| 对外模型名 | 文本 | 多图 | JSON Schema 结构化输出 | GPUStack 现场配置 |
|---|---|---|---|---|
| [qwen4-35b-a3b-ud-q4-k-xl](../../deploy/gpustack-models/models/qwen4-35b-a3b-ud-q4-k-xl.yaml) | 支持 | 支持 | 支持 | Basalt-Ada v0.7.3-ada.2，33,792 上下文，双路 |
| [qwen4-35b-a3b-ud-iq4-xs](../../deploy/gpustack-models/models/qwen4-35b-a3b-ud-iq4-xs.yaml) | 支持 | 支持 | 支持 | Basalt-Ada v0.7.3-ada.5，33,792 上下文，双路 |
| [qwen3.5-9b-fp8](../../deploy/gpustack-models/models/qwen3.5-9b-fp8.yaml) | 支持 | 拒绝 | 拒绝 | vLLM 0.34.0-r2，2,048 上下文，最多 20 条序列 |

每个支持项都覆盖 `stream=false` 和 `stream=true`。上下文是单次请求可容纳的输入和生成内容总量，以模型处理的 token 为单位。双路表示一个副本允许同时执行两条请求。对外并发还要经过 MaaS 的容量检查。

## 采纳依据与成本

- **已有业务负载。** [Q4_K_XL 双路测试](../../results/qwen4-video-20261214/DUAL-150.md)在无盘 RTX 4080 SUPER 上完成 150/150 窗，[IQ4_XS 复测](../../results/qwen4-video-20261214/IQ4-XS.md)覆盖每窗 60 图和结构校验。这是批量标注实测，生产调用频率未知。[现有 Chat](../../maas_platform/chat_connector.py) 只接收文本消息，客户直接发 Responses 请求会被拒绝。仅改模型配置无法补齐协议。接入后两种负载可共用 MaaS 授权和用量查询。
- **部署差距。** 12 月 15 日只读核对 GPUStack 2.2.3 的模型、路由和实例。三者均为 `authed`、1/1 就绪。两个 Qwen4 都是双路、分块 5,120、主机预留 768 MiB。Q4_K_XL 原仓库清单为单路，双路发布时已按现场参数更新归档。接入前，MaaS 目录中三者只有 9B 已接入，[现役后端](../../deploy/gpustack-models/backends/Qwen3.5-vLLM-custom.yaml)以纯文本模式启动。[#109](https://github.com/WTaoGitHub/cybercafe-maas/issues/109) 和 [#111](https://github.com/WTaoGitHub/cybercafe-maas/issues/111) 验证了 Chat，本轮另行验证了 9B 的原生 Responses。
- **首选原生转发，估计 4–6 人日。** 以三款模型原生接口通过预检为前提，协议预检 1 日，接入与计量 2–3 日，回归、文档与试点 1–2 日。复用[同步准入](../../maas_platform/sync_ingress.py)和[模型接入流程](../../deploy/maas/MODEL-ONBOARDING.md)，预计无需迁移客户数据或重部署模型。直接暴露 GPUStack 会绕开 MaaS 的凭据绑定和收据。
- **备选协议转换（本轮无需实施），预计另需 2–4 人日。** 若仅 9B 原生接口缺失，评估在 MaaS 把限定的文本请求转换成 GPUStack Chat，再重建 Responses 对象、事件序号、截断原因和用量。需维护两套测试样例，[Chat 流](../../maas_platform/chat_stream.py)的结束标记无法直接表达 Responses 终态。仅在预检证实缺口后选择该路径。若 Qwen4 的多图或结构化能力缺失，记录上游缺口和复现条件，单独评估后端版本变更。估算不含上游改造或等待测试资源的时间。

## 试点发布

2026-12-15 已按[客户手册](../api/README.md#34-responses)开放三款模型。MaaS 在流式与非流式请求中都默认关闭思考，9B 默认补 `reasoning.effort=none`，两款 Qwen4 补 `chat_template_kwargs.enable_thinking=false`。首版允许 9B 显式开启，Qwen4 只接受关闭。2026-12-16 起，9B 的 Chat 和 Responses 也仅接受关闭，显式开启时在准入前返回 422。9B 沿用原 Chat 的 20 路共享额度，两个 Qwen4 首次试点各一路，现已按[双路并发验收](../../results/responses-20261215/MAAS.md#双路并发验收)将每个就绪实例开放为两路，未增加凭据。

## 实施顺序

1. **验证上游（已完成）。** 遵循 [E8 交互边界](ENHANCEMENTS.md#e8-231-interaction-boundary)，三款均通过 GPUStack 逻辑模型入口调用 `/v1/responses`，无需 Chat 转换。已验证两种返回模式、截断用量和 Qwen4 的 [60 图业务模板](../../tests/deploy/qwen4_video/README.md#用原始业务模板复测-responses-接口)。9B 省略思考配置时短请求也可能耗尽输出预算，MaaS 默认传 `reasoning.effort=none`。流式按终态事件处理，无需等待 `[DONE]`。发送后禁止自动换协议重试。
2. **确定首版字段。** 接受 `model`、字符串或消息数组形式的 `input`、`instructions`、`max_output_tokens`、`temperature`、`top_p` 和 `stream`。仅支持无状态调用，省略 `store` 时显式下发 `false`。拒绝保存、按 ID 续聊、工具和后台执行，返回含参数名的 OpenAI 风格错误。Qwen4 增加 `input_text`、内嵌图片数据 URL 形式的 `input_image` 和 `text.format.type=json_schema`，限制图片数量、字节、解码尺寸和 Schema 复杂度，拒绝外部取图和远程引用。用[原模板](../../results/qwen4-video-20261214/README.md)核对 `strict=false`、8,192 输出上限和扩展参数 `seed`、`chat_template_kwargs.enable_thinking`。单测 `strict=true`，不支持时明确拒绝，禁止静默降级。
3. **接通 MaaS。** 在[模型适配器](../../maas_platform/adapters.py)中按模型声明允许的协议。补齐两个 Qwen4 的目录、版本、容量池、凭据绑定和[维护恢复探针](../../maas_platform/recovery.py)，仅启用 Responses。9B 沿用现有逻辑模型，Chat 与 Responses 共用同一容量池。两款 Qwen4 分池，均按就绪副本数 × 2 计算容量。核对 `GET /maas/v1/models` 只显示获授权模型。
4. **处理结果和用量。** 非流式校验响应对象的 `status`、`output` 与 `usage`。流式用 SSE（服务端发送事件，允许客户逐段读取）转发[标准事件](https://developers.openai.com/api/docs/guides/streaming-responses/)。逐段传递 `response.output_text.delta`，按[计量与对账](#计量与对账)处理终态，复用 MaaS 同步收据。
5. **接通客户代理。** 同步修改 [API 路由](../../maas_platform/api.py)、[请求体限制](../../maas_platform/limits.py)和[边缘代理](../../deploy/maas/edge.nginx.conf)。现有未列入同步路径的请求默认限 64 KiB，先按同步入口的 20 MiB 与代理对齐，实测 60 图编码后大小和超限拒绝。按[现有超时](../../maas_platform/sync_ingress.py)验证长请求，检查代理不缓冲流、不重试。更新 [OpenAPI 生成脚本](../../scripts/api/export_openapi.py)、客户手册及调用示例。

## 计量与对账

三款模型统一按 GPUStack 返回的实际输入、输出 token 分别计量。MaaS 记录用量，下游按模型定价。若按 token 计费，费用为输入量乘以输入单价，加上输出量乘以输出单价。

### 从上游用量生成收据

在[计量模块](../../maas_platform/metering.py)增加 Responses 用量解析，复用现有 `receipt(..., tokens_only=True)` 和 `persist`。沿用 [`TextChatUsage` 收据结构](../../scripts/api/export_openapi.py)，保留 `id`、`source_type=sync`、`source_id`、`model`、`revision`、`status=final`、`recorded_at` 和 `tokens`。无需新增收据表或查询接口。

| Responses 的 `usage` 字段 | Chat 的对应字段 | MaaS 收据或处理方式 |
|---|---|---|
| `input_tokens` | `prompt_tokens` | 写入 `tokens.input_tokens`，包括文本和图片的输入用量 |
| `output_tokens` | `completion_tokens` | 写入 `tokens.output_tokens`，按实际生成量记录 |
| `input_tokens_details.cached_tokens` | — | 已包含在输入量中，原响应保留明细，不重复累加 |
| `output_tokens_details.reasoning_tokens` | — | 已包含在输出量中，原响应保留明细，不重复累加 |
| `total_tokens` | `total_tokens` | 上报时校验是否等于输入量与输出量之和 |

输入量与输出量均须为非负 64 位有符号整数，校验通过时记 `tokens.status=available`、`tokens.source=upstream_reported`。成功响应缺少 `usage` 或数值无效时，仍生成一笔收据，记 `tokens.status=unavailable`，两项数量和来源均为 `null`，原因分别为 `UPSTREAM_USAGE_ABSENT` 或 `UPSTREAM_USAGE_INVALID`。不估算，不按零用量结算。

例如 [IQ4_XS 双路实测](../../results/qwen4-video-20261214/iq4-xs.csv)中，`dual5120` 的 061 窗输入 60 张图和提示词，收据应记录输入 24,884、输出 748，合计 25,632 token。图片张数仅用于业务统计，不写入 OCR 的 `successful_images` 或 `successful_pages`，也不按张重复计费。

### 何时入账

| 请求结果 | 处理规则 |
|---|---|
| 非流式 `status=completed` | 读取响应体的 `usage`，写入一笔最终收据，通过响应头 `X-Usage-ID` 返回收据 ID |
| 流式 `response.completed` | 确认事件内的 `response.status=completed`，读取 `response.usage`，入账后转发完成事件。正文片段和 `[DONE]` 均不触发入账 |
| `incomplete` 或 `response.incomplete` 且 `incomplete_details.reason=max_output_tokens` | 仅 `qwen3.5-9b-fp8` 和 `qwen4-35b-a3b-ud-q4-k-xl` 与 Chat 的 `length` 对齐，记一次推理成功并按实际用量生成收据。保留截断状态，非流式返回 `X-Usage-ID`，流式在发送终态前入账。历史记录不回填 |
| 其他模型的截断、未完成原因缺失或其他原因 | 保留响应状态和上游用量，不生成成功收据 |
| 派发前拒绝、明确失败或维护探针 | 不生成客户用量收据 |
| 派发后超时、断流或收到错误但无法确认结束 | 记 `UNKNOWN`，暂不结算，不自动重发、不隔离整卡。若已入账后客户端才断开，保留原收据 |

沿用[同步完成事务](../../maas_platform/sync_ingress.py)，用 MaaS 同步执行标识作为 `source_id`。[现有唯一约束](../../maas_platform/migrations/006_ocr_usage_records.sql)保证同一执行的 `(source_type, source_id)` 只对应一笔收据。重复终态不得重复入账。客户端重新提交属于新执行，成功后另计一笔。

### 复用现有查询接口

- 已知 `X-Usage-ID` 时，调用 `GET /maas/v1/usages/{ident}` 读取完整收据，`ident` 使用 MaaS 收据 ID。
- 流式响应头发出时尚未入账。流式对账或丢失响应头时，调用 `GET /maas/v1/usages?source_type=sync&model=qwen4-35b-a3b-ud-iq4-xs`，按 `start_time`、`end_time` 限定入账时间，沿用原过滤条件并将 `next_cursor` 作为下一页的 `cursor`。下游按收据 `id` 去重。9B 的 Chat 和 Responses 同属同步用量，仅按模型过滤会同时返回两者。
- [列表和详情](../api/README.md#用量列表分页与对账)均按项目隔离，直接读取完整收据中的 `tokens`，不传 `usage_type`。

## 验收与回退

| 用例 | 模型 | 两种返回模式都要验证的结果 |
|---|---|---|
| 纯文本 | 三款 | 字符串和消息数组均可调用，SDK 能提取正文，达到输出上限时能识别截断 |
| 多图、普通文本输出 | 两款 Qwen4 | 用可区分的图片检查数量与顺序，拒绝超限图片 |
| 文本、JSON Schema 输出 | 两款 Qwen4 | 解析 JSON 并按请求中的 Schema 校验，拒绝非法 Schema |
| 多图、JSON Schema 输出 | 两款 Qwen4 | 60 图原模板逐窗校验结构、顺序、双语和证据，记录首段及总耗时 |
| 权限与容量 | 三款 | 无凭据、越权、9B 图片或 Schema 请求在推理前被拒绝。9B 混合调用不超额，两个 Qwen4 分别验证单路和双路 |
| 用量对账 | 三款 | 每次成功执行仅一笔收据，列表、详情与最终上游用量一致。验证跨项目不可见、分页去重、9B 混合调用及多图无额外图片计量 |
| 异常与计量 | 三款 | 用量缺失、非法或总数不符时核对不可用原因。覆盖截断、拒绝、失败、超时、入账前后断流、重复终态和维护探针，逐项核对收据数和执行状态 |

先用本地模拟上游和独立测试库覆盖异常分支，回归原 Chat 和 OCR。再分别记录 GPUStack 原生入口、MaaS 客户入口的 HTTP 与 SDK 实测。流式额外检查首次正文到达时间、分段拼接与同次最终正文一致。仅向试点凭据开放，通过上述矩阵后再扩大授权。回退时关闭新增路径，排空在途请求，撤销新增绑定并恢复目录及代理配置，保留收据、9B Chat 和原 GPUStack 部署。
