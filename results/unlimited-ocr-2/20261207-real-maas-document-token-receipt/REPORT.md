# Unlimited-OCR-2 真实链路收据验收

2026-12-07，北京时间。在测试环境使用实机 GPUStack v2.2.3 私有逻辑模型路由，分别连接原生 SGLang 和严格核对版 SGLang 候选。客户端通过回环 HTTP 提交真实 PDF 到候选 MaaS API，正常 worker 从隔离 PostgreSQL 领取任务并通过 GPUStack 发送推理。两个阶段各用独立空测试库和制品目录。现网 MaaS 服务及正式收据保持现役配置。 [上游候选](../20261207-document-token-candidate/REPORT.md) · [此前收据测试](../20261207-maas-document-token-receipt/REPORT.md) · [Issue #11](https://github.com/WTaoGitHub/cybercafe-maas/issues/11)

## 验收边界

MaaS 使用 `c3f4e0a` 的服务与执行器代码。隔离进程只加入已核对的 SGLang 镜像摘要，结果的镜像来源仍记录实际摘要。模型、渲染与后处理版本沿用原配置。验收器在 MaaS 真实 HTTP 连接器记录每笔发送和同一次响应的摘要，并将原始响应交给正常的 OCR 解析及收据逻辑。截断对照只在该任务发出前把 `max_tokens` 改为 1。

每笔任务只允许一次执行尝试。MaaS 的任务详情、结果下载、按任务及按收据编号查询均经真实 HTTP API。通过响应正文摘要确认结果取自同一次推理，通过 PostgreSQL 记录核对尝试、派发、成功事件及唯一收据。

## 实测结果

| 样本 | 窗口数 | 上游统一输入 / 输出 | 任务 | MaaS 收据 |
| --- | ---: | --- | --- | --- |
| 单页 | 1 | 909 / 42 | 成功 | `available` |
| 四页 | 2 | 3621 / 185 | 成功 | `available` |
| 十页 | 4 | 9045 / 459 | 成功 | `available` |
| 单页截断 | 1 | 缺失 | 失败（`OUTPUT_INVALID`） | 无成功收据 |
| 旧引擎四页 | 2 | 缺失 | 成功 | `unavailable`（`UPSTREAM_USAGE_ABSENT`） |

三份新引擎成功结果的任务级输入逐笔等于上一轮离线参照，输出逐笔等于本次引擎完成计数。四份成功收据在两种查询、结果文件和数据库中逐笔一致，重提相同幂等键仍返回原任务。旧引擎的四页结果成功，旧标准用量为 4679／185／4864，统一字段缺失。截断对照的 GPUStack 响应为 HTTP 200 和 `finish_reason=length`，MaaS 记录派发结束、任务失败，成功事件和收据均为零，收据查询返回 HTTP 404。 [逐笔机器记录](measurement.json)

## 复跑

使用现有 PDF 样本生成器和真实链路验收器，供应相应私有逻辑模型名、不可变镜像摘要及该路由的专用 Key 文件。两个阶段分别以 `--mode unified` 和 `--mode legacy` 执行。每阶段提供一个独立空 PostgreSQL 库及新的输出目录。验收器只运行回环 MaaS HTTP 监听，GPUStack 经已授权的回环转发访问。 [PDF 样本](../../../tests/maas/fixtures/make_document_token_probe.py) · [验收器](../../../tests/maas/fixtures/verify_document_receipt_live.py)

## 恢复与清理

候选只临时占用一个原模型副本的 GPU 额度。首次准备因暂停中的控制容器拒绝执行管理命令，缩容请求未发送。解除暂停后经既有调节器运维接口确认暂停，再经 GPUStack 调整副本。

验收后恢复原模型 2/2。GPUStack 原生日志确认两个原实例均已监听、完成应用启动并进入 SGLang 就绪。原路由、授权和 Active 目标一致，副本调节器恢复 Apply、未暂停且无未决写入。候选实例和两条测试路由均已删除，专用用户、Key 和三张测试用量表均已核验清理。注销后的 Key 实测返回 HTTP 401。

临时 MaaS API、PostgreSQL、SSH 隧道均已退出，监听端口均已关闭。两份测试数据库和制品目录随本轮临时目录清理。控制端构建容器、构建文件和候选镜像引用已清理，专用 registry 的标签和不可变摘要均返回 HTTP 404。仅删除本轮新增且没有其他仓库引用的 4 个镜像数据块。worker 本地镜像缓存未独立核验。
