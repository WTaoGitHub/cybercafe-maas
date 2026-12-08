# Unlimited-OCR-2 三种文档输入上线

2026-12-07 19:10:52（北京时间），生产 MaaS API、执行器和容量观察器完成切换，恢复文档新任务提交。客户入口通过 `POST /maas/v1/tasks` 受理 `input.document.artifact_id`、`document_base64` 和 `document_url`。[Issue #102](https://github.com/WTaoGitHub/cybercafe-maas/issues/102)

## 切换与回退

- 发布源码为 `9a1cfed2ea8c23a275fc21804c7ba7449eeb1d5e`，`linux/amd64` 镜像为 `sha256:968900f403180c80556c58a9a468bd121f8249be230301e2a4a97c8cd71851e5`。旧镜像为 `sha256:0b2950fa4a98aa19ac53b216431e21c44b48ae0a0aca2004e25de86b7bceaf06`。主机已归档新旧镜像、构建源码、部署环境和上一版发布记录，并核验归档摘要。
- 26 项现网迁移摘要与候选内容完全一致。旧版、候选版和回退版顺序连接同一套隔离 PostgreSQL，均可读取保留的测试数据、校验迁移并渲染单页 PDF。三套生产业务角色的有效 Compose 配置仅变更镜像。
- 首次冻结验证从宿主机访问客户入口超时，随后解冻。改从已获准的业务网桥访问后，冻结时新键返回 HTTP 503 `MODEL_SUBMISSIONS_CLOSED`。共享派发排空后切换三角色，容量观察器发布可用容量为 7 的新鲜快照。三个 OCR 模型通过真实推理恢复探针，维护代次从 198 经 199 到 200。 [受控发布与回退手册](../../../deploy/maas/UNLIMITED-OCR-2-CONTROLLED-RELEASE.md)

## 客户入口验收

同一份公开的单页 PDF 分别经三种来源提交。三个任务均一次执行成功，下载产物含一个结果页。任务用量、成功页查询和产物内 `metering` 一致，三个文档 token 收据均为 `available`。下载产物没有旧的顶层 `usage`。文档 URL 同键重提返回 HTTP 200 和原任务 ID，两种来源同时提交返回 HTTP 422。

能力接口公布三种来源和 `pages`、`tokens`，默认期限为 900 秒、默认最大尝试次数为 2。内嵌 Base64 的现网请求验证了 3,600 秒任务期限。本次客户入口用例覆盖单页 PDF，90 MiB 的上传边界已有专门的生产验收记录。 [90 MiB 上线验收](../20261204-pdf-90mib-release/REPORT.md)

### 双页 PDF 复验

2026-12-08 10:09（北京时间），从生产客户入口以 150 DPI 分别提交同一份 39,042 字节的双页合成 PDF。URL 使用对应 Git 提交固定版本的公开镜像。核对了三个任务实际保存的输入，SHA-256 均与仓库样本一致。 [双页测试样本](../../../tests/maas/fixtures/ocr-service-verification.pdf)

| 输入方式 | 返回页序和内容标记 | 成功页数 | 输入 token | 输出 token |
|---|---|---:|---:|---:|
| `artifact_id` | 1 `ALPHA 2048` → 2 `BRAVO 4096` | 2 | 1,793 | 118 |
| `document_base64` | 1 `ALPHA 2048` → 2 `BRAVO 4096` | 2 | 1,793 | 118 |
| `document_url` | 1 `ALPHA 2048` → 2 `BRAVO 4096` | 2 | 1,793 | 118 |

三个任务均一次成功，各生成一条成功计量事件。三个下载结果的 `outputs` 完全一致。每笔任务的任务用量、收据查询及下载产物内 `metering` 一致，显式 `pages` 和 `tokens` 查询也与收据一致。复验已删除 3 笔任务、3 份收据、6 份制品和临时验证容器。

## 清理

清理并核验了 3 笔测试任务、3 份收据、6 份制品、3 条恢复探针活动以及隔离数据库、验证容器和临时目录。保留运行维护日志和 GPUStack 的原生监测记录。验收摘要归入主机正式发布目录。
