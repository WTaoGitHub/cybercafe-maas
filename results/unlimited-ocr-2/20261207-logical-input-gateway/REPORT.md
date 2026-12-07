# GPUStack 逻辑输入 token 透传验证

2026-12-07，北京时间。隔离环境使用 GPUStack v2.2.3、Higress 插件包 0.3.0、独立 Docker 网络和数据库卷。镜像沿用现役缓存版本，原生直达模式的合成 worker 和实例指向模拟上游。测试容器无宿主端口映射。请求只发到隔离 GPUStack 的逻辑模型 `/v1/chat/completions`。 [Issue #11](https://github.com/WTaoGitHub/cybercafe-maas/issues/11#issuecomment-7410347644)

| 请求 | HTTP | `prompt_tokens` | `completion_tokens` | `total_tokens` | `logical_prompt_tokens` |
| --- | ---: | ---: | ---: | ---: | ---: |
| 授权，上游含字段 | 200 | 8765 | 23 | 8788 | 2731 |
| 授权，旧后端省略字段 | 200 | 8765 | 23 | 8788 | 缺失 |
| 匿名 | 401 | — | — | — | — |

两笔授权请求的用量对象与对应模拟响应一致。以有效测试路由精确查询网关用量，2 笔累计输入 17,530、输出 46、合计 17,576，输入指标继续采集 `prompt_tokens`。SGLang 可以增加独立字段并沿用现有非流式链路。 [模拟上游夹具](../../../tests/maas/fixtures/mock_logical_prompt_usage.py) · [脱敏证据](evidence.json)

隔离实例改用 Docker 独立卷完成数据库初始化，在该实例内关闭镜像默认启用的 worker 接续插件，并使用独立 worker 心跳客户端。首轮逻辑请求触发模拟服务未正确读取分块请求体，补齐后两例均通过，也单独复验了带 `Content-Length` 的请求。试验容器、Docker 网络、数据库卷、一次性文件和本地复验监听已清理并复查。
