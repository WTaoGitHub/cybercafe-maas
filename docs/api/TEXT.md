# 纯文本生成

[全部模型组](README.md#按模型组接入) · [接入与认证](README.md#接入信息) · [Responses 参数](RESPONSES.md#请求参数) · [用量与收据](README.md#用量与收据)

## 支持的模型

`Qwen3.5-9B-FP8-POA` 只接收文本。Chat 和 Responses 均支持流式和非流式，思考模式固定关闭。两种接口共享[并发额度](RESPONSES.md#模型与额度)，每个请求独立计算上下文用量。token 是模型处理文本的计量单位。需要图片或指定 JSON 结构时，请使用 [`Qwen4-35B-A3B-Lite-EDL`](MULTIMODAL.md)。

Chat 和 Responses 的[同步时限均为 60 秒](README.md#生成模型同步超时)。流式首次正文与后续正文停顿各限 30 秒，持续输出不会延长总时限。客户端总超时还需留出上传、等待准入和网络传输时间。

现有调用可继续传入 `qwen3.5-9b-fp8`。MaaS 返回的模型 ID 统一为 `Qwen3.5-9B-FP8-POA`，包括流式分片和用量收据。详见 [Qwen 模型 ID](README.md#qwen-模型-id)。

## 快速开始

设置 [MaaS 环境变量](README.md#base-url)，然后按客户端使用的协议选择下面一种请求。两种调用各自发起一次推理。

### Responses

```bash
curl -sS -i "${MAAS_BASE_URL}/maas/v1/responses" \
  -H "Authorization: Bearer ${MAAS_API_KEY}" \
  -H "Content-Type: application/json" \
  -d '{"model":"Qwen3.5-9B-FP8-POA","input":"17 + 25 等于多少？只回答数字。","max_output_tokens":64}'
```

- `input` 可传字符串或纯文本消息数组。`max_output_tokens` 控制输出上限。省略思考参数即可，显式传参只接受 `reasoning.effort=none` 或 `chat_template_kwargs.enable_thinking=false`，二选一。不要传图片、`seed`、`min_tokens` 或 `text.format.type=json_schema`，会返回 422。见[完整参数表](RESPONSES.md#请求参数)。
- 成功时检查 `status=completed`，读取 `output` 中的文本，或使用 [Python SDK](RESPONSES.md#python-sdk) 的 `result.output_text`。流式时读取 `response.output_text.delta`，以 `response.completed` 确认成功。见[响应示例](RESPONSES.md#快速开始)及[用量与截断](RESPONSES.md#用量截断与重试)。

## 文本 Chat

通过 `POST /maas/v1/chat/completions` 发送文本，使用获准访问该模型的 Bearer Key。

```bash
curl -sS -i "${MAAS_BASE_URL}/maas/v1/chat/completions" \
  -H "Authorization: Bearer ${MAAS_API_KEY}" \
  -H "Content-Type: application/json" \
  --data-binary @- <<'EOF'
{
  "model": "Qwen3.5-9B-FP8-POA",
  "messages": [{"role": "user", "content": "用一句话解释什么是显存。"}],
  "max_tokens": 64,
  "stream": false
}
EOF
```

### 请求参数

- `messages` 支持 `system`、`user`、`assistant` 角色，至少有一条 `user` 消息。内容可用字符串或 `{"type":"text","text":"..."}` 组成的数组。
- `max_completion_tokens` 或 `max_tokens` 二选一。MaaS 接受 1–2048，默认 512。`Qwen3.5-9B-FP8-POA` 的输入包含指令、历史消息和聊天模板。输入不足 2048 token 时，引擎按 `min(请求上限, 2048 - 输入 token 数)` 限制输出。输入 1800 token 时，默认最多生成 248 token。输入达到或超过 2048 token 时，返回 `400 UPSTREAM_REJECTED`。
- 流式和非流式均支持 `min_tokens`（整数 0–2048）。例如，`"min_tokens": 180, "max_tokens": 256` 让引擎至少生成 180 个 token 后才允许自然结束。省略或传 0 时允许随时自然结束。超时或断流可中断响应。下限超过请求上限时返回 `422 SYNC_INPUT`。若只超过调整后的有效上限，则返回 `400 UPSTREAM_REJECTED`。
- 支持 `temperature` 和 `top_p`。`chat_template_kwargs.enable_thinking` 可省略或传 `false`，传 `true` 返回 422。

### 响应与计量

- 从 `choices[0].message.content` 读取回复。`usage` 保留上游用量，可能缺失、为 `null` 或只含部分字段。缺少 `prompt_tokens` 或 `completion_tokens` 时，MaaS 仍返回回复，收据中 `tokens.status=unavailable`，输入、输出计数均为 `null`。可用响应头 `X-Usage-ID` 查询 `/maas/v1/usages/{ident}` 核对收据。
- 按当前部署配置，`Qwen3.5-9B-FP8-POA` 每个就绪副本最多同时处理 20 笔同步请求，额度满时返回 `429 SYNC_CAPACITY`。超时且结果未确认时，非流式或开流前返回 `503 UNKNOWN_BACKEND_ACTIVITY`，开流后连接仍可写时发送 `error` 事件。请按[同步重试规则](README.md#同步推理的-429-和-503)区分未派发和结果未知的请求。

### 流式响应

给纯文本请求设置 `"stream": true`。响应类型是 `text/event-stream`。客户端按服务端逐条推送的事件（SSE）读取 `choices[0].delta.content`，并以 `data: [DONE]` 确认正常结束。传 `"stream_options":{"include_usage":true}` 且上游提供用量分片时，MaaS 在完成标记前转发该分片。此时 `choices: []`，`usage` 也可能只含部分字段或为 `null`。

MaaS 在收到上游结束标记后写入一笔最终用量收据，然后发送 `[DONE]`。流式响应头发出时收据尚未生成。可[按调用方请求号查询](README.md#按请求号查询同步用量)，或用 `GET /maas/v1/usages?source_type=sync&model=Qwen3.5-9B-FP8-POA` 配合时间范围核对。即使收到用量分片，收据仍可能因上游重复报告等异常标记计数不可用，对账以收据为准。

出现断流时，MaaS 可能已经提交收据，也可能还无法确认结果。若连接仍可用，流中会返回 `error` 记录。再次发送属于新请求，请先核对收据。

两种协议均按输入和输出 token 计量。切换协议时请同时调整请求字段、正文读取和流式结束判断，见[协议对照](README.md#文本生成协议对照)。
