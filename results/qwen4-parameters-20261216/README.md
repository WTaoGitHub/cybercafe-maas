# Qwen4 Chat 随机种子和 Responses JSON 对象实测

2026-12-16，现役 `qwen4-35b-a3b-ud-q4-k-xl`。固定 `seed` 能影响首次采样，但重复请求仍可能生成不同正文。首次测试时 MaaS Chat 尚未开放 `seed`。后续双接口对照结果支持在 [Qwen4 Chat](../../docs/api/MULTIMODAL.md#chat-参数) 中开放相同参数。Responses 支持 `text.format.type=json_object`，输出达到上限时可能只得到部分 JSON。

后续已完成 [MaaS 发布及客户入口验收](MAAS.md)，覆盖两个接口的流式和非流式请求。下文记录发布前的 GPUStack 逻辑路由实测。

## 验证范围

使用授权测试凭据，按 MaaS 的 `vision_chat_input` 或 `responses_input` 生成请求，再分别补入待测的 `seed` 或 `text.format`。保持关闭思考，串行调用 GPUStack 的 `/v1/chat/completions` 和 `/v1/responses` 逻辑路由。未通过线上 MaaS 客户入口，未在现役 MaaS 写入收据。以下结果只反映本次部署和输入。

## Chat 采样

每次只传一条 `user` 消息，固定 `top_p=1.0`。每轮将流式、非流式分别与省略种子、0、1、42、1234、99991 组合，共 12 次请求。每组实验用 Python `random.Random(1216)` 初始化一次，逐轮打乱请求顺序。流式开启 `stream_options.include_usage`，按顺序拼接 `choices[0].delta.content`。非流式取 `choices[0].message.content`。按原文 UTF-8 的 SHA-256 前 12 位十六进制字符去重。

主提示词为 `Invent a code of five random lowercase English words separated by hyphens. Reply with the code only.`

下表分别统计两组实验。每组 4 轮，共 48 次。只生成首个 token 时使用 `temperature=1.5`、`max_tokens=1`，全部因 `length` 结束。生成完整正文时使用 `temperature=1.0`、`max_tokens=24`，全部因 `stop` 结束。两组温度不同，只在各组内对比种子。

| seed | 首个 token 的文本（8 次） | 非流式不同正文数（4 次） | 流式不同正文数（4 次） | 合计不同正文数（8 次） |
|---|---|---:|---:|---:|
| 省略 | dr、h、d、lan、swift | 4 | 4 | 8 |
| 0 | dr | 4 | 4 | 7 |
| 1 | vel | 4 | 4 | 5 |
| 42 | br | 3 | 3 | 5 |
| 1234 | dr | 3 | 4 | 4 |
| 99991 | cr | 4 | 4 | 8 |

首个 token 在每个固定种子下都 8 次一致，省略种子时出现 5 种结果。不同种子也可能得到相同首个 token。完整正文即使固定种子和传输方式，每 4 次仍出现 3 至 4 种结果，无法保证逐字复现。

另用 `Pick a random uppercase English letter from A to Z. Output just the letter.` 做对照。`temperature=1.0`、`max_tokens=1`，共 6 轮，72 次均为 `Q`，包括省略种子的请求。因此仅凭这条提示词无法判断种子是否生效。三组共 168 次请求。

## Responses 采样和双接口复测

Responses 用 `responses_input` 处理一条 `user` 消息，直接传入 `seed` 或省略该字段，将 Chat 的 `max_tokens` 换成 `max_output_tokens`。沿用上面的三组实验和请求顺序，共 168 次。流式正文按顺序拼接 `response.output_text.delta`，并与终态正文核对。下表每格统计 4 次流式和 4 次非流式。

| seed | Responses 首个 token 的文本 | Responses 不同完整正文数 |
|---|---|---:|
| 省略 | bright、ember、dr | 8 |
| 0 | dr | 3 |
| 1 | br | 2 |
| 42 | br | 4 |
| 1234 | dr | 4 |
| 99991 | cr | 3 |

另做 80 次交替请求，每对使用相同参数，轮换先请求的接口。`seed=1` 和 `seed=42` 的首个 token 各对比 8 对，两个接口都返回 `br`。首次 Chat 测试中 `seed=1` 返回的 `vel` 未在复测中重现，无法据此认定两个接口存在差异。

完整正文实验中，省略种子时 8 对均不同。`seed=1` 和 `seed=42` 各有 8 对正文逐对相同，但跨轮次分别出现 2 种和 3 种正文。固定种子可以提高一致性，不能作为逐字复现的保证。

## Responses JSON 对象

设置 `temperature=0`、`"text":{"format":{"type":"json_object"}}`。图片使用 128 × 128 纯色 PNG。每行各做一次非流式和一次流式，流式拼接正文与终态正文一致。

| 输入 | 结果 | 每次输入 / 输出 token |
|---|---|---:|
| 纯文本，要求返回成功标记 | `{"ok":true}` | 37 / 6 |
| user 依次提供蓝图和红图，要求按顺序返回颜色 | `{"first":"blue","second":"red"}` | 176 / 10 |
| assistant 历史消息附红图，user 询问颜色 | `{"color":"red"}` | 113 / 6 |
| user 提供红图，`max_output_tokens=1` | `incomplete`，原因 `max_output_tokens`，仅返回 JSON 开头 | 96 / 1 |

将 8 份上游响应在本地 MaaS 回放，核对 [OpenAPI](../../docs/api/openapi.yaml) 和临时数据库中的收据。6 次完成、2 次达到输出上限，每次均按实际上游用量生成一笔收据。客户端应等到完成后再解析 JSON。双图请求可复用 OpenAPI 中的 `visionJsonObject` 示例。
