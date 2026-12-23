# GPUStack 无盘 worker 预登记

2026-12-07 从 Server 卸载。2026-12-10 集群 2 的恢复配置使用 GPUStack 2.2.3、此插件 0.4.0 和无盘 Bootstrap。2026-12-23 新 PC 升至 0.5.0。[现役和回退镜像](../../deploy/maas/control-plane/stacks/gpustack-core/services.yaml) 见 `cluster_2_enrollment`。构建时以该节的无插件基础镜像为 `GPUSTACK_BASE_IMAGE`，以本目录为构建上下文，使用 [Dockerfile.enrollment](../../deploy/maas/control-plane/stacks/gpustack-core/Dockerfile.enrollment)。在原 Server Compose 上叠加 [compose.enrollment.yaml](../../deploy/maas/control-plane/stacks/gpustack-core/compose.enrollment.yaml)，通过 `ENROLLMENT_KEY` 只读挂载与 Bootstrap 配对的私有密钥。切换前核对现有受管节点的有效会话，回退时核对所有已经签发或轮换的身份。[恢复计划与验收记录](https://github.com/WTaoGitHub/cybercafe-maas/issues/6#issuecomment-7575921014)

E8 候选版 0.5.1rc1 合并了 0.5.0 的硬件标签和 0.4.1rc2 的双版本接续逻辑。须在 v2.2.3 和 v2.3.1 分别运行 P2，旧版验收仅作对照。v2.3.1 原生注册保留已有 Worker UUID。插件只在绑定和一次性许可均通过校验后，在消费许可的事务中生成新 UUID，保持 Worker ID 不变。旧状态即使用新凭据提交也应被拒绝。详见 [0.4.1rc2 的 E8 实测记录](https://github.com/WTaoGitHub/cybercafe-maas/issues/9#issuecomment-7867551198)。

P1 插件面向 PostgreSQL 和一个指定的 Docker 集群。安装 wheel 后，同时设置以下两项才能启用入口。

- `MAAS_WORKER_ENROLLMENT_CLUSTER_ID` 指定集群 ID。
- `MAAS_WORKER_ENROLLMENT_KEY_FILE` 指向 MaaS 与插件专用的 Bearer 密钥文件，建议使用随机生成的 32 字节十六进制密钥。

MaaS 通过内部链路调用 `POST /internal/maas/worker-enrollment`，发送 `cluster_id` 和完整的 NVIDIA `gpu_uuid`。成功响应包含 `cluster_id`、`worker_id`、`worker_name` 和 `external_id`。名称和 `external_id` 均使用标准化的 `GPU-…`，其中 UUID 的十六进制字母为小写。相同绑定重复请求返回同一个 ID。已有同名记录但绑定不同、绑定不唯一或记录正在退役时返回 `409`。

预登记行以 `initializing` 状态建档，GPU 清单为空，等待原生 worker 注册。worker 的本次启动需要配置响应中的名称和 `external_id`。预登记的 Bearer 凭据只用于 MaaS 服务与插件之间的调用。

## 集群 2 的硬件标签（0.5.0）

[需求与验收 #160](https://github.com/WTaoGitHub/cybercafe-maas/issues/160)。在 GPUStack 2.2.3 上启用集群 2 的 `required` 接续模式后，插件随 `POST /v2/worker-status` 更新受管无盘 worker 的硬件标签。预登记和心跳不触发更新。存量节点在下一次有效上报时补齐，无需重新注册。

| 标签 | 来源 | 示例 |
|---|---|---|
| `gpu-vendor` | NVIDIA 厂商名转小写 | `nvidia` |
| `gpu-model` | 四位 RTX 型号，保留 Ti 和 SUPER 后缀 | `5070`、`4080-super`、`4070-ti-super` |
| `gpu-memory` | 单卡 `memory.total` 字节数四舍五入到最接近的 GiB | `12g` |

插件只维护这三个键，手工改写同名键会在下次有效上报时被纠正。其他标签保留。仅当会话有效、只上报一张卡且其 UUID 匹配登记的 `external_id` 时才生成标签。多卡、缺失信息或未识别型号保留上一次标签。因此标签只表明最近一次识别到的硬件，不能用于判定在线状态或可用显存。插件不修改模型选择器或副本配置。

在本目录用 Python 3.11 及以上执行 `python -B -m unittest test_worker_labels`。按下文 P2 隔离流程设置 `MAAS_WORKER_ENROLLMENT_CLUSTER_ID=2`，运行 `python -B verify_p2.py`，脚本会先建空集群 1，再验证受管节点补标、旧会话拒绝、同卡接续及普通节点隔离。可在另一个全新实例上设置集群 1 验证不生成标签。禁止在现役数据库上运行脚本。

发布前对照 [E8 交互边界](../../docs/framework/ENHANCEMENTS.md#e8-231-interaction-boundary)，核对同名标签占用情况和现有模型的 `worker_selector`、`gpu_selector`。用上述 Dockerfile 构建候选镜像，按原接续流程切换，核对标签和选择器。回退到旧镜像后停止自动维护，已写入的标签仍会保留。

### 2026-12-23 新 PC 现役验收

北京时间 22:19:18 暂停无盘登记与接续，22:20:01 完成 GPUStack 2.2.3 健康检查并恢复接续。仅替换 Server 镜像，沿用原状态卷。切换前 6 台受管 worker 均无硬件标签。到 22:20:29，在线的 1、2、3、6 号均自动补齐 `nvidia / 4080-super / 16g`，7 号自动补齐 `nvidia / 5070 / 12g`。未手工写标签或重启 worker。5 号自 12 月 15 日起未上报，仍为 `not_ready`，待上线后另核对。

通过 GPUStack API 对比切换前后快照，6 台 worker 的身份、原标签和设备一致。18 个模型的选择器、放置策略及目标副本数均未变化，18 条路由及其目标一致。4 个原实例均在运行，实例 ID、所在节点和重启计数未变。此次未发起推理请求。

## P2 接续许可

设置 `MAAS_WORKER_HANDOFF_MODE=required` 启用 PostgreSQL 会话状态和原生注册入口的许可检查。安装或启用这项策略时，应在任何受管 worker 首次注册之前启用。只有预登记时使用 `GPU-…` 外部 ID 的配置集群 worker 进入此策略。

MaaS 使用同一服务凭据调用 `POST /internal/maas/worker-handoff`，提交 `worker_id` 和本次启动的 UUID `session_id`。后续接续额外提交 `previous_session_id` 和 `fence_receipt`。MaaS 负责确认旧实例已经退出或已隔离，并签发对应凭据编号。插件核对当前会话，并要求曾注册的旧 worker 为 `not_ready` 且心跳已经过期。许可过期同样需要显式核对旧会话后处理。

插件撤销旧 worker 的服务身份和 API key，返回有效期五分钟的 `registration_token`。引导程序将许可传给原生 `GPUSTACK_TOKEN`。插件只允许它用于匹配的原生注册请求，在交给原生处理前持久化消耗状态。注册中断时保留 `registering` 或 `uncertain` 供人工核对。受管 worker 的心跳和状态通过同一行锁校验并写入，避免旧请求排队后覆盖新会话的记录。

P2 验收覆盖新发起的 HTTP 注册和状态请求。系统凭据对受管 worker 和目标集群的原生修改入口受限，目标集群的加入凭据及 manifests 仅供有权限的管理用户获取。受管 worker 也不能读取其他集群的加入凭据。MaaS 确认退出或隔离时，还需核对旧进程、已建立的隧道和在途推理。受管记录应保持许可检查开启，直到完成受控退役或迁移。

0.3.0 会在接续前检查旧 worker 在服务端登记的隧道。MaaS 私有退役入口 `POST /internal/maas/worker-retire` 接收 `worker_id`、`gpu_uuid`、当前 `session_id` 和 `fence_receipt`。确认旧会话、离线、隧道和模型放置引用后，撤销原生凭据并硬删除受管记录。未发放许可的占位记录用空 `session_id`。受管记录的原生 DELETE 返回 409，避免进入 Docker 供应商软删除流程。

`verify_p1.py` 和 `verify_p2.py` 分别在全新、仅容器回环可达的 GPUStack 实例中运行。默认校验 v2.2.3，测试目标版本时设置 `EXPECTED_GPUSTACK_VERSION=v2.3.1`。Server 启动前装入 wheel，使用临时 PostgreSQL、首次创建的 Docker 集群、禁用内嵌 worker，并在容器环境中设置 `GPUSTACK_BOOTSTRAP_PASSWORD` 和上述插件配置。P1 使用默认模式。P2 需要将两个验证脚本放在同一目录，并启用 `required` 模式。脚本使用合成 GPU 清单，P2 仅通过临时数据库模拟心跳和许可超时。

### 复现 E9-INC-001

`verify_restart.py` 使用含现行插件的 GPUStack 2.2.3 镜像、全新专属数据库卷和 `--network none`，没有主机发布端口。以 `--advertise-address 127.0.0.1 --gateway-mode embedded --port 80 --api-port 30080 --disable-worker` 启动。将 `verify_restart.py`、`verify_p1.py` 和合成的 `enrollment.key` 放在容器内 `/run/e9-lab`，仅在测试容器中使用该目录和专属数据库卷。设置集群 ID 1、许可检查 `required`、登记密钥文件 `/run/e9-lab/enrollment.key`，使用以 `LabOnly-` 开头的独立管理员口令。

容器内执行 `python -B /run/e9-lab/verify_restart.py setup`。等待结束后，停止并重新启动同一个测试容器，沿用专属数据库卷。回环 API 恢复后执行 `python -B /run/e9-lab/verify_restart.py verify`。脚本只对本轮合成记录模拟过期和离线，最终汇报已注册、有效许可、过期许可和未签发四种状态。完成后清除该测试容器、数据库卷和测试目录。

当前复现预期为有效许可仍可注册，过期许可的重发及尚未签发记录的首次签发均返回 409。这套用例确认已知问题能复现；改动后的上线验收还需证明等待首次注册的身份和有效许可可跨重启，过期许可可通过受支持流程重新发放，同时旧凭据仍被拒绝。[现场状态](../../results/maas-control-plane-batch4-20261203/REPORT.md#重试核对与隔离复现)

### 验收候选镜像的两次重启

在上述全新隔离环境中逐步执行，使用新的合成许可，并在有效许可的五分钟期限内完成。先执行 `verify_restart.py setup` 建立已注册、许可有效、许可过期、尚未签发四种状态。每次重启测试容器并等 API 就绪后执行 `verify_restart.py gate`，共两次。然后执行 `verify_restart.py accept`。命令均使用容器内的 `python -B`。每轮用全新的测试卷和凭据目录；同一轮的重启沿用原测试卷和目录。

`gate` 用公开 API 核对集群、worker ID、名称、外部 ID 和系统身份，另核对待注册记录的状态及心跳。差异报告只输出用例名和字段名。重复检查同一次启动仅计一次。通过两次后，`accept` 验证原凭据心跳、有效许可首次注册、过期许可受控重发、未签发记录首次领证、同卡接续及旧凭据拒绝。命令失败时保留失败步骤，停止候选交接。对存量误迁移身份的恢复及候选切回原镜像仍需独立验收。

第 4 批历史交接使用集群 1。当前集群 2 的验收将 `MAAS_WORKER_ENROLLMENT_CLUSTER_ID` 设为 `2`，脚本会另外创建一个空的默认集群。诊断旧版本时使用 `verify`。执行过 `verify` 或 `accept` 的用例已经消耗许可，再次验证需重新建档。

[E5.F3 跟踪记录](https://github.com/WTaoGitHub/cybercafe-maas/issues/16)
