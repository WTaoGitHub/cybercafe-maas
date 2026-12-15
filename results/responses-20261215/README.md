# GPUStack 原生 Responses 预检

2026-12-15 · [#136](https://github.com/WTaoGitHub/cybercafe-maas/issues/136) · [接入计划](../../docs/framework/RESPONSES-API-PLAN.md) · [42 次请求的指标](matrix.csv)

**三款模型均可直接使用 GPUStack 的 `POST /v1/responses`。** 正式矩阵共 42 次，36 次正常完成，6 次按预期截断。全部返回 HTTP 200，输入、输出和总量校验均通过。9B 无需转换为 Chat。后续 [MaaS 试点发布与验收](MAAS.md)单独记录客户入口与收据结果。

| 模型 | 后端版本 | 非流式 | 流式 | 已测输入和输出 |
|---|---|---:|---:|---|
| `qwen3.5-9b-fp8` | vLLM 0.34.0-r2 | 5/5 | 5/5 | 字符串、消息数组、独立指令、截断、关闭思考 |
| `qwen4-35b-a3b-ud-q4-k-xl` | Basalt-Ada v0.7.3-ada.2 | 8/8 | 8/8 | 字符串、消息数组、独立指令、截断、双图顺序、两种 Schema、60 图结构化输出 |
| `qwen4-35b-a3b-ud-iq4-xs` | Basalt-Ada v0.7.3-ada.5 | 8/8 | 8/8 | 同上 |

## 对 MaaS 实现的影响

1. **按终态判断结果。** 21 次流式请求都有 `response.created` 和唯一的 `response.completed` 或 `response.incomplete`，均未发送 `[DONE]`。逐段拼接 `response.output_text.delta` 与同次终态正文一致。终态事件的 `response.usage` 和非流式的 `usage` 均含 `input_tokens`、`output_tokens`、`total_tokens`、缓存和思考明细。流中还可能有额外的耗时字段。以输入和输出两个计数入账，不按事件数计算。
2. **截断可确认。** 要求列出 1 到 500，限 16 个输出 token。两种模式下三款模型均返回 `status=incomplete`、`incomplete_details.reason=max_output_tokens`，输出量均为 16。9B 输入 30，Qwen4 输入 41。按计划保留实际用量，截断不写完整成功收据。
3. **9B 需明确思考选项。** 正式矩阵前另测 `17 + 25`，仅设置温度 0、`store=false` 和 128 的输出上限，省略思考参数。两种模式均输入 25、输出 128，其中思考 128，无正文并截断。思考 token 占用输出预算。相同问题传 `reasoning.effort=none` 或 `chat_template_kwargs.enable_thinking=false` 均得到 42，输入 27、输出 3、思考 0。建议 MaaS 对 9B 默认使用已验证的 `reasoning.effort=none`，在接口文档注明。后续 MaaS 试点已采用该默认值。
4. **Qwen4 支持所测结构约束。** `strict=false` 的整数结果为 42。另设 `strict=true`，提示词要求红色而枚举仅允许蓝色，两款模型都返回了符合枚举的蓝色。这里只验证特定 Schema。双图顺序和 60 图模板另行验证，后者使用 `strict=false`。

## 60 图业务模板

| 模型 | 模式 | 请求字节 | 输入 token | 输出 token | 总 token | 标注段数 |
|---|---|---:|---:|---:|---:|---:|
| Q4_K_XL | 非流式 | 4,725,184 | 24,884 | 1,027 | 25,911 | 3 |
| Q4_K_XL | 流式 | 4,725,183 | 24,884 | 905 | 25,789 | 2 |
| IQ4_XS | 非流式 | 4,725,183 | 24,884 | 946 | 25,830 | 2 |
| IQ4_XS | 流式 | 4,725,182 | 24,884 | 914 | 25,798 | 2 |

四次均通过结构、顺序、双语和证据非空检查。各次独立生成，未评估标注准确性。最大样例超过 MaaS 未列入同步路径时的 64 KiB 默认值，在计划的 20 MiB 以内。两个流分别收到 904 和 913 段正文，比最终输出 token 数各少 1。不能用正文片段数量替代上游计量。

## 复测和范围

- [按探针说明](../../tests/deploy/qwen4_video/README.md#验证三款-qwen-的原生-responses-与用量)运行 `probe_responses.py --window`，使用[原始业务模板](../../tests/deploy/qwen4_video/README.md#用原始业务模板复测-responses-接口)首个样本。素材为 [60BASE 固定版本](https://huggingface.co/datasets/60base/korea-household-egocentric-samples/tree/3a2d7390f907bea8e3b61698071549319ba4f426) 的 `folding-clothes.mp4`，按评估许可仅用于内部推理，校验源视频摘要后以 FFmpeg 7.1 抽帧。仓库仅保留汇总和逐请求指标。
- 现场使用 GPUStack 2.2.3 鉴权逻辑路由，串行请求、`store=false`，无自动重试。表格只统计最终版本探针的一轮，省略思考参数的对照和开发期间试跑另计。结束后三个模型各 1/1 就绪，实例重启数均为 0。未更改部署。
- 本地检查覆盖用例构造、流末尾有无 `[DONE]`、缺失或重复终态、错误事件、正文不一致、枚举冲突、负数、布尔值、明细越界和总量错误。现场未主动断开连接或制造上游故障。
