# Qwen4 双接口 seed 发布与客户入口验收

2026-12-16，现役 MaaS 已发布 [9ceba3f0](https://github.com/WTaoGitHub/cybercafe-maas/commit/9ceba3f07f4a70614e53b2bb58ba9c02e79cd334)。`qwen4-35b-a3b-ud-q4-k-xl` 的 Chat 和 Responses 在流式与非流式下均支持顶层 `seed`。共发起 72 次客户推理请求，48 次成功，24 次按预期在派发前拒绝。

## 发布

基于现役 `096bd232` 镜像，仅更新 `chat_connector.py`、`responses_connector.py`、`responses_stream.py` 和 `sync_ingress.py`。这次切换同时发布了 Responses 达到输出上限时的成功计量、Qwen4 图片角色校验、9B 消息数组的 user 校验和 Qwen4 JSON 对象输出。未改变 GPUStack 模型部署、授权或容量策略。

发布前校验镜像内文件摘要、参数边界和有效配置。暂停接单后确认没有活动任务、派发、占用槽位或等待请求，再切换 API、执行器和容量观察器。9B 和两款 Qwen4 的恢复探针均成功，暂停约 10.4 秒。恢复后 Q4_K_XL 可用并发为 2，三个服务的文件摘要均与目标提交一致。控制平面保留了原镜像、原发布登记和回退清单。

## 客户入口实测

从独立测试容器经现役客户 HTTP 入口和已授权的试点凭据，调用 `POST /maas/v1/chat/completions` 和 `POST /maas/v1/responses`。使用[发布前采样实验](README.md#chat-采样)的五个随机英文单词提示词，各发一条 user 消息，`top_p=1`。Chat 流式开启 `stream_options.include_usage`，核对 `[DONE]`。Responses 流式核对拼接正文与终态一致。

完整生成设置 `seed=42`、`temperature=1.0`，输出上限为 24 token。四次正文均为 `drizzle-compass-thistle-furnace-pebble`。本次输出一致，不能保证跨请求或跨时间逐字复现。

| 接口 | 流式 | HTTP | 结束原因或状态 | 输入 / 输出 token |
|---|---|---:|---|---:|
| Chat | 否 | 200 | stop | 45 / 12 |
| Chat | 是 | 200 | stop | 45 / 12 |
| Responses | 否 | 200 | completed | 45 / 12 |
| Responses | 是 | 200 | completed | 45 / 12 |

首个 token 实验设置 `temperature=1.5`，输出上限为 1 token。前五组每种调用方式各两次，第二轮反向执行。`null` 组每种方式一次。

| seed | 请求数 | 首个 token 的文本 |
|---|---:|---|
| 0 | 8 | 均为 `dr` |
| 42 | 8 | 均为 `br` |
| 99991 | 8 | 均为 `cr` |
| 2147483647 | 8 | 均为 `dr` |
| 省略 | 8 | `dr`、`br`、`d` |
| null | 4 | `m`、`br`、`l`、`dr` |

这 44 次请求均返回 HTTP 200，每次用量为 45 个输入 token、1 个输出 token。Chat 返回 `finish_reason=length`，Responses 返回 `status=incomplete` 且 `incomplete_details.reason=max_output_tokens`。

两接口和两种传输方式均验证了 Qwen4 的 `-1`、`2147483648`、`true`、`"42"`、`1.0`，以及 9B 的 `seed=42`。这 24 次请求均返回 `422 SYNC_INPUT`，没有授权派发或收据。

## 对账与清理

按服务端请求 ID 关联准入日志中的执行标识摘要，再核对试点项目、模型和成功状态。48 次成功各生成一笔收据，包括 22 次 Responses 截断。客户用量列表和全部 48 条详情均与响应的输入、输出计数一致。24 次非流式请求返回匹配的 `X-Usage-ID`，24 次流式请求均无该响应头。

在同一事务中仅清理已逐笔核验的 48 条合成收据、48 条成功事件和 48 条执行记录，提交后复查均为零，客户用量列表也已复核。保留发布、维护和推理审计记录。
