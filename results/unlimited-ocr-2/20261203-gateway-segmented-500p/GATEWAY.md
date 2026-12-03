# GPUStack 对 OCR 请求返回 413 的位置及精确上限

2026-12-03，现网 GPUStack 2.2.3 的 `unlimited-ocr-2-nfs` 在 `POST /v1/chat/completions` 上允许的最大未压缩 JSON 请求体为 **104,857,600 字节（100 MiB）**。超过一个字节时，内置 Higress 网关中的 Envoy 在读取请求体期间生成 HTTP 413。[现网数据](gateway-boundary.json)

| 单页 OCR 请求体 | 客户端发完的字节 | HTTP | Envoy 超限计数（前 → 后） | 响应 |
|---:|---:|---:|---:|---|
| 104,857,600 字节 | 104,857,600 | 200 | 2 → 2 | 1 页，`finish_reason=stop` |
| 104,857,601 字节 | 104,857,601 | 413 | 2 → 3 | `Payload Too Large` |

两次请求使用同一路由、凭据和单页图像，客户端在同一条有效 JSON 的末尾补普通空格到目标字节数，发送完整 `Content-Length`。返回头 `Server` 均为 `istio-envoy`。每次发起前和收完响应后读取现网 Envoy 管理接口 `/stats?format=json&filter=downstream_rq_too_large`，对 HTTP 连接管理器的同名计数求和。恰好超出一个字节时，计数增加一，与 Envoy 对请求缓冲超限产生本地回复的行为一致。[Envoy 对 413 的说明](https://www.envoyproxy.io/docs/envoy/latest/faq/debugging/why_is_envoy_sending_413s.html)

通过网关管理接口读取已生效的扩展和监听配置，确认 `higress-system.gpustack-model-router` 启用在聊天路径，位于 `gpustack-model-mapper` 之前。安装的 GPUStack Higress 插件包为 0.3.0。GPUStack 将该路由器绑定到 `gpustack-generic-proxy-router`。它需要从完整 JSON 中取 `model` 以选择上游，因此要求 Envoy 缓冲请求体，并设置请求体缓冲上限。现网活动配置中没有显式的 `maxBodyBytes` 值。插件代码默认使用 100 × 1024 × 1024 字节，与相邻字节的实测吻合。[GPUStack v2.2.3 路由器注册](https://github.com/gpustack/gpustack/blob/v2.2.3/gpustack/gateway/__init__.py#L539-L559) · [v0.3.0 默认值](https://github.com/gpustack/gpustack-higress-plugin/blob/v0.3.0/extensions/gpustack-generic-proxy-router/main.go#L114-L130) · [设置缓冲上限](https://github.com/gpustack/gpustack-higress-plugin/blob/v0.3.0/extensions/gpustack-generic-proxy-router/main.go#L302-L333)

此上限约束发送给 GPUStack 的完整序列化请求体。原 PDF 大小、客户端成功写入网络栈的字节数以及 OCR 使用的页窗口是不同的量。上轮约 98 MB 的两份源 PDF 分别产生 397.59 MiB 和 1,000.14 MiB 的 JSON，均超过现网入口上限。[整份请求结果](../20261203-gateway-500p/REPORT.md)
