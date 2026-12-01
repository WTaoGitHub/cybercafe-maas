# 正式链路 UNKNOWN 重试验收

2026-12-01，北京时间。使用测试租户通过线上 API 提交一个 Unlimited-OCR-2 异步任务，最大尝试次数为 2，任务时限 480 秒。确认正式 executor 的套接字发出推理 POST 后，通过 GPUStack 原生接口将副本从 1 缩到 0。停止测试提交和客户轮询，使用服务端只读采样。

- 首次采到 0 Ready 后 1.872 秒，旧尝试为 UNKNOWN，任务为 RETRY_WAIT，MaaS 模型并发上限为 0。
- 随即恢复期望副本为 1 并恢复自动调节。首次采到 0 Ready 后 67.030 秒，正式 executor 登记第二次派发。两次 token 摘要不同，旧尝试仍为 UNKNOWN。
- 第二次后端尝试为 COMPLETED，任务为 SUCCEEDED。首次采到成功时距离 deadline 还有 383.969 秒。该任务有 1 个结果引用、1 条 MaaS 成功用量事件、1 条 OCR 回执。
- Unlimited 恢复到 1/1，全程无需关 VPC。测试凭据、授权、业务数据、原生用量和运行目录已清除，绑定文件散列核对一致。

[Issue #95](https://github.com/WTaoGitHub/cybercafe-maas/issues/95)
