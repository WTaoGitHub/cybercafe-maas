# Qwen3.5-9B-FP8 上下文边界实测

2026-12-16，现役 `qwen3.5-9b-fp8` 使用 [vLLM 0.34.0-r2，最大上下文 2,048 token](../../deploy/gpustack-models/models/qwen3.5-9b-fp8.yaml)。输入还有生成空间时，允许请求 2,048 个输出 token。引擎会按剩余空间缩小输出预算。实际生成量还受自然结束影响。

## 验证方式

在现役 MaaS API 容器内使用 `chat_input` 和 `responses_input` 生成请求，串行调用 GPUStack 逻辑路由 `/v1/chat/completions` 和 `/v1/responses`。未直连 worker 或引擎，未通过客户入口写入现役 MaaS 收据。以下 HTTP 状态码来自 GPUStack，MaaS 参数校验结果单列。

使用获授权的测试凭据，固定 `temperature=0`，沿用 MaaS 的关闭思考设置。Chat 发送一条 user 消息，流式开启 `stream_options.include_usage`。Responses 使用字符串输入。生成测试文本的 Python 表达式为 `'Input:' + ' x' * n + '\nIgnore the input. Answer only OK.'`。

本次两种接口在 `n=8、9` 时分别报告 31、32 个输入 token。按目标输入量减 23 选取 `n`，逐项核对成功响应的 `usage`。该差值仅适用于本次文本和模板。共向 GPUStack 发送 44 次请求（含校准和复测），34 次 HTTP 200，10 次 HTTP 400。

## 省略输出上限

MaaS 默认向上游传 512。下表每行均覆盖两种接口的流式和非流式，结果一致。预算列读取 Responses 返回的 `max_output_tokens`。Chat 不回显预算，检查实际输出量和结束原因。

| 含模板输入 token | Responses 预算 | 实际输出 token | Chat 结束原因 | Responses 状态 |
|---:|---:|---:|---|---|
| 1,536 | 512 | 2 | stop | completed |
| 1,537 | 511 | 2 | stop | completed |
| 1,800 | 248 | 2 | stop | completed |
| 2,046 | 2 | 2 | stop | completed |
| 2,047 | 1 | 1 | length | incomplete，原因 max_output_tokens |
| 2,048 | — | — | HTTP 400，无剩余空间 | HTTP 400，无剩余空间 |
| 2,049 | — | — | HTTP 400，输入超限 | HTTP 400，输入超限 |

## 显式设置上限和下限

- 请求输出上限 2,048，输入 31 时，两种接口的流式和非流式均正常结束，实际输出 2，Responses 回显预算 2,017。输入 2,047 时均截断，输出 1。
- Chat 输入 2,047，`max_tokens=512`。两种模式下 `min_tokens=1` 均生成 1 个 token，`min_tokens=2` 均返回 HTTP 400，错误说明有效上限只有 1。
- 显式请求输出上限 2,049 时，两种接口的两种模式均被 MaaS 请求转换函数拒绝，错误为 `422 SYNC_INPUT`。这 4 次校验没有发往 GPUStack。

## 截断收据复核

另取默认上限、输入 2,047 的两份 Responses 响应（计入上述 44 次），将原始 JSON 和 SSE 分别交给本地 [MaaS 计量实现](../../maas_platform/responses_connector.py) 和独立 PostgreSQL 处理。两次均保留 `incomplete` 和 `max_output_tokens` 原因，分别写入一次 `SUCCEEDED`、一个成功事件和一笔收据，输入 2,047、输出 1。只有非流式返回 `X-Usage-ID`。此项验证不代表现役 MaaS 已发布新计量逻辑。
