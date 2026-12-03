# E9 第 6 批 · 遗留项退役和原机回退

2026-12-03，回收基线中的 11 个已退出历史容器。旧文档 GC、历史压力采样已停用。普通 Bootstrap 保留兼容服务。新 PC 有 14 个 MaaS / GPUStack 运行容器。第 2–5 批的 12 个旧容器仍是原机回退点。worker 56 的首次接入继续按 E9-INC-001 跟踪。[Issue #10](https://github.com/WTaoGitHub/cybercafe-maas/issues/10) · [原机归档操作](../../deploy/maas/control-plane/archive/README.md)

## 遗留项决定

| 项目 | 处置及依据 |
| --- | --- |
| 5 个冷、热启动试点容器 | 回收 `maas-warm-execution-r1`、`maas-cold-execution-r1`、`maas-cold-observer-r1`、`maas-cold-executor-r1`、`maas-cold-api-r1`。各自保留原定义、挂载路径和可写层快照。 |
| 3 个旧文档容器 | 回收 `maas-document-api-m2`、`maas-document-executor-m2` 和 `maas-document-api-m2-pre-aeca549`。现役文档模型由统一 MaaS API 和执行器处理。历史归档保持停机恢复口径。 |
| 3 个旧无盘引导容器 | 回收 `maas-control-bootstrap-diskless-before-cfde6d4`、`maas-control-bootstrap-diskless-before-shutdown` 和 `maas-control-bootstrap-diskless-pre-nfs-20261117`。保留原代码挂载和签名发布，现役签发状态和第 4 批回退容器各自保留。 |
| 历史 GC | 停止 `maas-document-history-gc`，关闭自动重启。它连接独立的旧文档库，旧文件目录只剩两个锁文件，现役服务无挂载引用，未找到 systemd 或 cron 调用。保留停用容器及独立镜像快照。 |
| 压力采样与失败状态 | 归档并禁用 `maas-replica-pressure.service`。旧采集器与现役控制器引用的输入路径不一致，旧采集器无输出，现役策略的压力采样处于禁用状态。清除 4 条已无单元文件、定时触发或活动进程的失败状态，保留原日志和结果。 |
| 普通 Bootstrap | 保留独立监听、独立发布与兼容回退。近期访问记录中有两次成功的配置请求。兼容母版和恢复流程仍待迁移验收。 |
| 49 个基线目录 | 5 个仍由现役容器引用，22 个有旧容器、归档定义、发布登记或单元引用，5 个属于备份或恢复材料，其余 17 个包含历史试验、运行证据、配置或恢复材料，保留原路径。审计逐项归档。没有移走目录、删除数据卷、回放客户数据或把凭据带离原机。 |

归档间的核对包括原有 11 个历史容器和旧 GC 共 12 个。每项先以本机快照和原配置创建同定义容器，核对镜像、进程参数、网络模式、重启策略、挂载身份和权限。随后用各自归档镜像在禁网、只读挂载条件下启动验证进程，检查全部挂载可读及应用模块可加载。原定义的重建检查不启动旧业务写入者。重建与隔离检查全部通过后，才回收 11 个原历史对象。

## 收尾验收

- 受信下游通过现役客户 HTTP 提交同步 OCR 和一笔异步任务。同步结果成功，异步幂等重提复用原 ID，两份计量收据分别只记一次，输入读回及结果下载成功。匿名业务请求被拒，客户入口拒绝运维路径。现役运维 HTTPS 的授权控制状态查询正常。
- 本地用独立 PostgreSQL 跑了 27 项动态准入、任务派发和计量测试，全部通过。现网发布新鲜额度 7，三池就绪数为 4、2、1，调节器仍为 Apply，无未确认写入。现役副本无需为了收尾测试调低。
- 原镜像仓库固定摘要读取成功。普通引导 1 份、无盘引导 7 份现役发布通过 TLS、授权读取和签名验证。第 5 批在役 worker 重连和隔离注册的证据仍有效，本轮未安排新的 VPC 启动。
- 首次归档时 Docker 的弃用提示混入镜像 ID 输出，改按归档标签读取 Docker 返回的身份后完成验证。删除前复核发现 Docker 返回的挂载数组顺序可以变化，按挂载目标排序后核对所有挂载内容，再执行回收。

## 现役 14 个容器

| 分组 | 容器与职责 | 启动方、状态和原机回退 |
| --- | --- | --- |
| GPUStack | `gpustack-core-server-1` 接收 worker、模型管理和推理调用 | GPUStack Compose，独占原 GPUStack 状态卷。第 4 批保留原容器及镜像。[GPUStack 清单](../../deploy/maas/control-plane/stacks/gpustack-core/services.yaml) |
| MaaS 核心 | `maas-core-api-1` 受理和查询，`maas-core-executor-1` 派发，`maas-core-capacity-observer-1` 发布额度，`maas-core-ops-https-1` 提供运维入口，`maas-control-db-1` 保存任务数据库，`maas-consumer-private` 提供客户 HTTP | 核心四角色由 MaaS Core Compose 管理，数据库由原 Compose 管理，客户 HTTP 由原 systemd 及防火墙策略管理。持久状态在原数据库卷和文件卷。[核心角色与回退](../../deploy/maas/control-plane/stacks/maas-core/README.md) |
| 观测与调节 | `maas-ops-gpu-uptime-sampler-1`、`maas-ops-gpu-daily-reporter-1`、`maas-ops-replica-controller-1` 分别承担采样、日报和调节 | MaaS Ops Compose，各角色独立权限和写入锁，调节日志与策略挂载保持可回退。[独立角色与回退](../../deploy/maas/control-plane/stacks/maas-ops/README.md) |
| worker 基础服务 | `maas-worker-infra-registry-store-1` 保存镜像，`maas-worker-infra-bootstrap-diskless-1` 提供无盘引导和接入，`maas-control-bootstrap` 提供普通引导 | 仓库和无盘服务由 MaaS Worker Infra Compose 管理。保留镜像卷、无盘签发与两种签名发布。普通引导由原 Docker 定义启动。[基础服务与回退](../../deploy/maas/control-plane/stacks/maas-worker-infra/README.md) |
| worker 入口 | `maas-worker-gateway-gateway-1` 统一转发普通、无盘和仓库 TLS | Worker Gateway Compose，从受控目录挂载配置、证书和仓库授权。第 5 批保留三个前任代理供逐组回退。[入口与回退](../../deploy/maas/control-plane/stacks/worker-gateway/README.md) |

隔离重建容器、下游测试容器、临时 PostgreSQL 及监听进程全部退出，未发布测试宿主机端口。两条计量收据、一个异步任务、两条制品记录及其文件、关联的活动和用量记录均按本轮 ID 清理。项目原有工作区改动和原机现役配置保留。
