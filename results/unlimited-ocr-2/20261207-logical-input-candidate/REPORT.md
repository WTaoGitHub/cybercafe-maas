# Unlimited-OCR-2 分窗前输入 token 候选验收

2026-12-07，北京时间。先在独立 GPUStack v2.2.3 实测非流式 JSON 的新增字段透传及旧后端缺字段行为。通过后，从固定原生 SGLang 镜像构建候选，在当前测试环境临时腾出一张 GPU，用 GPUStack 私有逻辑模型路由串行验收。正式 MaaS 收据沿用成功页口径，`tokens.status=unavailable`。 [隔离透传报告](../20261207-logical-input-gateway/REPORT.md) · [Issue #11](https://github.com/WTaoGitHub/cybercafe-maas/issues/11#issuecomment-7410347644)

## 候选变更与验证

候选只在完整成功的非流式文档响应增加 `usage.logical_prompt_tokens`。沿用原模板和原有图像切块、视觉槽位计算，按整份原始文档各页位计算一次。候选计数覆盖本轮正常适配器生成的行内 RGB PNG，逐页读取图像几何。现有窗口执行用量仍由 `prompt_tokens` 等字段报告。

候选父镜像的 Chat 源码比官方 wheel 多原有的流式拒绝检查。首次构建的 SHA-256 守卫拦截差异。复核后固定两个已知摘要并保留该检查。容器构建内 CPU 自检通过。16 份独立请求与离线参照一致，额外验证 32 组处理器 token 序列在补丁前后完全一致。现有收据及文档适配器回归 42 项通过。 [候选构建层](../../../deploy/unlimited-ocr-2/Dockerfile.logical-usage) · [计数补丁](../../../deploy/unlimited-ocr-2/patch_logical_usage.py) · [本地自检](../../../deploy/unlimited-ocr-2/test_logical_usage.py)

首次 GPU 试跑的首笔由网关返回 HTTP 503，原因是上游连接被拒，客户端发送一次后停止。原自定义后端省略健康检查路径，GPUStack 可在 TCP 服务开始监听前判为 Running。第二轮只给临时候选后端设置原生 `/health` 就绪门。GPUStack 日志核对了模型 ready、监听端口与分配端口一致及路由目标 Active。稳定观察 15 秒后才开始新一轮，两轮使用同一候选镜像和推理参数，实例落在不同 worker。 [GPUStack 就绪实现](https://github.com/gpustack/gpustack/blob/v2.2.3/gpustack/worker/serve_manager.py#L1741-L1789)

## 端到端结果

10:34:33.916–10:35:43.689（北京时间），18 笔均 HTTP 200 且一次完成。87 个原页标记顺序正确，窗口数符合每三页一窗。新字段逐笔精确等于离线参照。两笔重复请求的请求体和逻辑计数各自与原值相同。标准用量仍满足 `total_tokens = prompt_tokens + completion_tokens`。 [矩阵复验工具](../../../tests/maas/fixtures/verify_document_logical_usage.py) · [逐笔机器记录](measurement.json)

| 请求 | 离线参照 | `logical_prompt_tokens` | `prompt_tokens` | 实际窗口数 |
| --- | ---: | ---: | ---: | ---: |
| `scale-01-150` | 909 | 909 | 909 | 1 |
| `scale-02-150` | 1813 | 1813 | 1813 | 1 |
| `scale-03-150` | 2717 | 2717 | 2717 | 1 |
| `scale-04-150` | 3621 | 3621 | 4679 | 2 |
| `scale-05-150` | 4525 | 4525 | 5583 | 2 |
| `scale-06-150` | 5429 | 5429 | 6487 | 2 |
| `scale-07-150` | 6333 | 6333 | 8442 | 3 |
| `scale-08-150` | 7237 | 7237 | 9346 | 3 |
| `scale-09-150` | 8141 | 8141 | 10250 | 3 |
| `scale-10-150` | 9045 | 9045 | 12198 | 4 |
| `mix-a3-before-150` | 3621 | 3621 | 4679 | 2 |
| `mix-a3-before-200` | 3621 | 3621 | 4679 | 2 |
| `mix-a3-after-150` | 3621 | 3621 | 4679 | 2 |
| `mix-a3-after-200` | 3621 | 3621 | 4679 | 2 |
| `scale-04-150-repeat` | 3621 | 3621 | 4679 | 2 |
| `mix-a3-after-200-repeat` | 3621 | 3621 | 4679 | 2 |
| `contrast-small-before-150` | 2991 | 2991 | 4027 | 2 |
| `contrast-small-after-150` | 2991 | 2991 | 3419 | 2 |

## 恢复与清理

原 Unlimited-OCR-2 部署恢复 2/2。通过 GPUStack 原生接口核对两个实例的 SGLang 就绪日志和监听端口，原路由目标和原授权一致，副本调节器恢复 Apply、未暂停且无未决写入。两轮候选后端、模型、路由、测试用户和 Key 均已清除。复查专用身份的汇总、明细和归档用量均为零。

候选镜像的独立仓库标签已验证返回 404，清理了本轮新增且其他仓库无引用的 4 个 blob。控制端候选及父镜像临时标签、构建目录和登记的容器、网络及卷均已核验清理。GPUStack 原生接口核验了候选实例已停止，未独立核验 worker 的本地镜像下载缓存。
