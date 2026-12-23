# KC 客户入口的 Qwen4 长输出超时

2026-12-22 北京时间 14:33 起 · [#155](https://github.com/WTaoGitHub/cybercafe-maas/issues/155) · [MaaS 发布对照](LIVE.md) · [复测工具](../../tests/maas/fixtures/README.md#kc-客户入口长输出计时)

**统一公网入口两种非流式调用均在约 30 秒返回 502。Chat 流式持续有正文，仍在约 120 秒报错。Responses 流式超过 120 秒后正常结束。** 单独调用 KC 公布的区域 HTTPS 入口，Responses 非流式在 60 秒触发 Nginx 等待响应头超时。

## 统一公网入口

用已授权的 Qwen4 测试凭据调用 `Qwen4-35B-A3B-Lite-EDL`。Chat 使用 `max_tokens`，流式附带 `stream_options.include_usage=true`。Responses 使用 `max_output_tokens`。每笔使用不同的虚构城镇提示词，客户端连接等待 10 秒，读取等待 390 秒，未注入延迟或自动重试。表中单位为秒，客户端从发起请求计至收到完整终态或错误。MaaS 执行时长按活动创建至终态记录计算。

| 接口 | 流式 | 申请 token | 客户端耗时 | 客户端结果 | MaaS 记录 |
|---|---|---:|---:|---|---|
| Chat | 否 | 24,576 | 30.186 | 502 `cluster_forward_failed` | 201.05 秒成功，输出 24,576 |
| Responses | 否 | 24,576 | 2.538 | 200，自然结束 | 2.19 秒成功，输出 221 |
| Responses | 否 | 20,480 | 30.190 | 502 `cluster_forward_failed` | 81.96 秒成功，输出 9,145 |
| Chat | 是 | 21,504 | 120.292 | 200 后流内 `internal_error` | 119.97 秒记录 `UNKNOWN`，无最终收据 |
| Responses | 是 | 22,528 | 121.305 | 200，`response.completed` | 120.89 秒成功，输出 13,559 |

- **30 秒**。两笔 502 的请求 ID 均能关联到 KC 节点的接收日志。Chat 的节点用量记录在 120.013 秒后标记错误，日志显示请求上游失败。没有取得统一入口的内部计时配置，30 秒是两次客户端实测值。首笔 Responses 自然结束，保留为短请求对照。
- **120 秒**。Chat 首段 0.720 秒，最后一段 120.264 秒，最大正文间隔 0.092 秒。KC 执行器明确记录 `Gateway execution timed out: run_plan cancelled` 和 `Request timed out after 120s`。客户只收到部分内容，未看到正常结束标记。KC 错误记录中的输出统计不能替代 MaaS 最终用量。
- **超过 120 秒的成功样本**。Responses 首段 0.673 秒，最后一段 121.151 秒，最大正文间隔 0.072 秒。客户、KC 和 MaaS 的输出计数均为 13,559。此样本只证明连续输出能跨过 120 秒，未测试长时间无正文或更长的总时限。

## 区域入口对照

使用同一凭据和模型访问 KC 节点配置中公布的公网入口，经过区域 Web Nginx，未直连后端。两套节点均运行 `prod-454`。区域 Web 访问日志能找到区域对照请求，未发现统一入口上述五笔对应的 Web 访问行。

- Responses 非流式申请 13,312。60.247 秒返回 HTML 504，无客户请求 ID。按时间、路径和唯一对应请求核对，区域 Nginx 明确记录 `upstream timed out` 和 `while reading response header from upstream`。MaaS 在 111.92 秒完成，输出 13,312。区域通用 `/v1/` 的读取等待为 60 秒，约束[相邻两次上游读取的间隔](https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_read_timeout)。
- Chat 非流式申请 22,528。120.247 秒收到 HTTP 502 `provider_error`。节点执行从发起到上游 HTTP 报错相隔 120.002 秒，KC 用量记录为 120.016 秒。该路径 Nginx 读取等待为 600 秒。两次非流式 Chat 都在节点约 120 秒报错，日志没有指明具体由哪个后端计时器触发。MaaS 在 156.35 秒完成，输出 22,528。

## 计量与复核

按 KC 请求 ID、节点日志、时间窗、输入输出计数和 MaaS 执行记录交叉核对。首轮两笔同一毫秒派发，按短答用量和终态区分。两套节点本地用量表中查到 5 笔，未查到两笔客户端失败的非流式 Responses。不能由此判断客户实际扣费。7 笔中 MaaS 完成 6 笔，各有一条用量事件和一份收据，合计输出 83,341 个 token。**四笔非流式长请求的客户都收到 5xx，MaaS 都完成了生成。** 重发前需核对执行与结算情况，避免重复消耗。

Chat 流式断开后 MaaS 无法确认推理结束，按[终态规则](../../docs/framework/SYNC-INFERENCE-TIMEOUT.md)保留一条 `UNKNOWN`，没有成功计量事件或最终收据。现场总数从 297 变为 298。保留真实调用及对账记录，未修改任何 KC 或 MaaS 运行配置。收尾时无派发占用和等待请求，容量有效，MaaS 健康检查通过。
