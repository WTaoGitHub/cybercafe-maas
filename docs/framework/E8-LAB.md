# E8 独立环境升级演练

2026-12-19 · [E8 升级验证](https://github.com/WTaoGitHub/cybercafe-maas/issues/9) · [E5 母版验证](https://github.com/WTaoGitHub/cybercafe-maas/issues/6)

## P0 镜像与依赖

用 `docker buildx imagetools inspect quay.io/gpustack/gpustack:<版本>` 核对以下 SHA-256。拉取时以 `@sha256:<摘要>` 固定内容并指定平台。下表只证明发布清单存在，启动、心跳及派发须分别实测。

| 版本 | 索引 | linux/amd64 | linux/arm64 |
| --- | --- | --- | --- |
| v2.2.3 | `55ecc762950a32641b6a4d96195c0662ef72998eaeeda31bba0e8e218d41afef` | `4e11b05a7920029dbd7934432445c672cf23625e30f8db7f77b7d51ba8a22b6b` | `e86c8009b1676ccd0852c3af17a12ca35847f7fb005ed2da69ec72657370bec4` |
| v2.3.1 | `2573799fd23f9973838323e93ca0c23b41ea29b8fd8a28bdb1f12ba93c5d0f6a` | `1fe30248cba64a337234640dc3f04db88819aaccfda17a95cf4403d76673c82b` | `7b65f9f490ea50cc53fd3b61bbe3ce9053b98343166424422b31ed905e341726` |

| 上游声明 | gpustack-runner | gpustack-runtime | gpustack-higress-plugins |
| --- | --- | --- | --- |
| [v2.2.3](https://github.com/gpustack/gpustack/blob/v2.2.3/pyproject.toml) | 0.1.27.post4 | 0.2.1 | 0.3.0 |
| [v2.3.1](https://github.com/gpustack/gpustack/blob/v2.3.1/pyproject.toml) | 0.1.32.post5 | 0.2.7.post2 | 0.5.1.post2 |

- [集群 2 清单](../../deploy/maas/control-plane/stacks/gpustack-core/services.yaml)记录的是本地镜像 ID。用固定的 AMD64 基础镜像和[构建文件](../../deploy/maas/control-plane/stacks/gpustack-core/Dockerfile.enrollment)重建测试镜像，单独记录结果。核对登记插件 0.4.0、`required` 模式和挂载，避免将重建结果误标为现役镜像。
- [登记插件](../../plugins/gpustack-worker-enrollment/maas_worker_enrollment.py)、[签名配置检查](../../maas_bootstrap/client.py)、[Server 预检](../../maas_bootstrap/worker.py)均限定旧版本。先复现不兼容，再按[交互边界](ENHANCEMENTS.md#e8-231-interaction-boundary)复验。保留 E5 的 x86_64 和单张 NVIDIA 卡检查。
- 两版源码的 `backend_framework_filter.py` 和 `custom_backend_resource_fit_selector.py` 均有 CPU 路径。普通集群使用 `custom_framework: cpu` 和 `cpu_offloading: true`，只通过 GPUStack 部署。核对两个实例实际分布及请求返回的实例标识，不固定 Worker。ARM64 Mock 结果不覆盖真实 GPU 或无盘母版验收。

## 独立环境实测 · 2026-12-19

- E8-Control 运行 Ubuntu 24.04.5 AMD64，4 vCPU、6144 MiB、4 GiB Swap。两台 UTM Worker 均为 Ubuntu 24.04 ARM64、QEMU 硬件虚拟化、2 vCPU、4096 MiB、24 GiB 动态磁盘。三台机器使用桥接网络，Docker Engine 29.10.2、Compose v5.8.1。
- 两台 Worker 的 SSH 主机密钥分别与启动串口核对。各自的 cloud-init 已完成，QEMU Guest Agent 与 Docker 均在运行。控制面到两台 Worker 的 SSH 端口可达，两台 Worker 均可回连控制面网络。GPUStack 注册与模型调度另验。
- v2.2.3 AMD64 基础镜像内四个包的版本符合上表。用仓库 Dockerfile 断网构建，测试镜像 ID 为 `sha256:a06c9a1959b8dea246baa269bd7715e93b2b3ec4e8991d198893f2aa2c38d571`。实测包清单只含一个 MaaS 插件，即登记插件 0.4.0。
- 复用 [Server Compose](../../deploy/maas/control-plane/stacks/gpustack-core/compose.yaml) 和[登记插件覆盖配置](../../deploy/maas/control-plane/stacks/gpustack-core/compose.enrollment.yaml)，使用独立网络、空卷、新生成的引导口令和登记密钥。内置 PostgreSQL 初始化完成，日志确认插件加载。空库初始化不覆盖带数据跨版本迁移。
- 经内置网关检查，`/version` 返回 `v2.2.3 (1cfcbbf)`，`/readyz` 和 `/healthz` 返回 200。匿名读取集群和匿名 POST 登记接口均返回 401。管理员登录后核对集群、Worker 和模型列表初始为空，再通过 API 创建 Docker 集群 1（普通 CPU）和 2（无盘演练）。

## 带数据升级前的验收 · 2026-12-19

- [母版验证机](https://github.com/WTaoGitHub/cybercafe-maas/issues/6#issuecomment-7867684104)与控制面并行空载启动通过。仅装有 Ubuntu 24.04.5 AMD64 的验证机使用 2 vCPU、2048 MiB、32 GiB 动态磁盘。安装引导客户端、封装及克隆待验。
- 只读 NFS 4.2 的同一份 Mock 配置在两台 ARM64 主机及 Worker 容器内摘要一致。独立仓库匿名读和读者写均为 401，发布者可创建并取消上传，两台读者冷拉取成功。Mock 镜像使用 Python 3.12 Alpine，摘要为 `sha256:a61437486b6b183606604f9dbe041ffb56086f044a2fb428a845ecd32d5a8193`。
- v2.2.3 的版本预检曾报证书错误。将测试 CA 挂入容器并指定 `SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt` 后，两台 Worker 均以原 ID 恢复就绪。普通 Worker 的 TLS 入口只允许测试节点，内部登记路径返回 404。
- GPUStack 自动将两个 CPU 副本分配到不同 Worker。匿名调用 401，受限推理密钥的 6 次请求均为 200，覆盖两个实例。独立 MaaS 的容量观察器只能经回环代理读取 GPUStack 模型列表，写入返回 405。容量模式从静态切到 `gpustack_ready` 后保持可用。9 次成功客户请求对应 9 条独立计量，匿名失败和恢复探针未增加用量。
- [登记插件候选](https://github.com/WTaoGitHub/cybercafe-maas/issues/9#issuecomment-7867551198)在两版 Server 上各通过 5 组预登记、7 组接续测试。另在隔离的 v2.2.3 集群 2 构造已注册、许可有效、过期和未签发四种合成状态，复制冷卷到候选版后两次启动均未改变身份基线，[重启验收](../../plugins/gpustack-worker-enrollment/verify_restart.py)通过。
- 控制面备份包括两个 PostgreSQL 逻辑转储、GPUStack 冷卷、配置及镜像，逐文件校验通过。Worker 身份和状态在各自来宾内另存。移交仅记录检查结果，备份含测试凭据。
- Server 在冷卷副本上升级到 v2.3.1（`458030e`），迁移版本从 `c4d7e8f9a0b1` 变为 `c8d3e6f1a902`。两台 v2.2.3 Worker 在升级后均有新心跳。MaaS 发出 4 次成功请求，覆盖两个实例，计量由 9 增至 13。
