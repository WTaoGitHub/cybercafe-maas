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

## 逐台升级和副本重建

- 通过 GPUStack 将存量探针路由的单个主目标权重从 100 改为 0，读回 `scoring`、`least-load` 启用、会话亲和关闭、`fail_open=false`。目标 ID、模型绑定及 `authed` 权限不变。两次重复核对均无写入。这里只验证一条存量路由。
- 保留 Worker 状态，先升级 A，再升级 B。混跑、两台均升级、重建后分别用 MaaS 发起 4 次成功请求，三组均覆盖两台，独立计量从 13 依次增至 17、21、25。匿名请求返回 401，未计量。
- 旧探针漏读分块请求体。修复后使用 ARM64 镜像（提交 `c0e3328e`，摘要 `sha256:48d629c9b946e996475aac05e9bdc77c2ed07efa7d286928d4a6456c621d6d9c`），经 GPUStack 更新后端版本，副本缩至 0 后确认实例列表为空，再扩至 2。实例 3、4 替换 1、2，自动分布在两台 Worker。四次 350 毫秒延迟请求耗时 380–590 毫秒，注入的 503 返回预期错误。

## 单侧失联与恢复 · 2026-12-19 北京时间

滚动升级 B 时，实例先回到 `running`，Worker 仍为 `unreachable`。网关访问日志在 21:32:11 和 21:32:19 共记录 3 次以 B 为最终上游的 503。A 仍可接单。

两次复测均只停 B 的 Worker 容器，等待 39 秒再启动。每次从 GPUStack API 读取 Worker 和实例状态后，向逻辑模型发送一笔有请求 ID 的同步请求。使用请求 ID 对照网关访问日志。若 UUID 版本位从 4 变为 9，要求其余位相同且时间差小于 200 毫秒。下表只统计 B 被读为不可达期间的请求，时间取网关请求开始时间。

| 复测 | B 的实例状态 | A 成功 | 网关连接 B 失败并返回 503 | 最后一次失败 |
| --- | --- | ---: | ---: | --- |
| 两台均为 v2.3.1，使用重建实例，默认健康阈值 | unreachable | 149 | 1 | 21:38:11.895 |
| 同上 | running | 34 | 3 | 21:39:11.248 |
| 原生阈值 1，冷却 70 秒，恢复爬坡 5 秒 | unreachable | 136 | 0 | 无 |
| 同上 | running | 48 | 3 | 21:41:22.252 |

两轮全程分别匹配 242、252 笔请求。判定前另有 5、6 次 503。A 在所有采样中均为就绪。第二轮 21:41:20.347 读到 B 的实例已运行，21:41:39.329 才读到 Worker 就绪。期间的 3 次 503 均指向 B，标志为 `UF,URX`。访问日志只给出最终上游，已足以否定不可达时零派发，无法还原所有重试。

**验收中断。** 需要 GPUStack 在 Worker 不可达或实例未就绪时阻止该目标接单，并能逐次核对首次派发和重试。已恢复第二轮前的路由插件配置，读回权限一致，两台就绪，恢复检查 8/8 成功并覆盖两台。保留 v2.3.1 环境和升级前备份。负载交换、全部不可用、完整业务回归、E5 克隆及 v2.2.3 备份回退演练尚未完成。

## 从升级前备份恢复 v2.2.3 并复测 · 2026-12-19

**两版均未满足不可达 Worker 零派发。** 在同一独立环境，v2.2.3 也出现了实例先恢复为 `running`、Worker 仍为 `unreachable` 时网关把请求发给 B 并返回 503 的情况。这个现象在旧版也能复现。两版的路由策略和状态持续时间不同，不能仅凭错误数判定版本变化的影响。

### 恢复核对

- 核对 v2.2.3 控制面五项备份以及两台 Worker 的身份和状态校验和。另存 v2.3.1 冷卷、数据库、配置、Worker 状态和两轮记录。保留升级后的 MaaS 数据库及其 25 条计量。
- 从旧镜像归档加载 Server 和 MaaS，GPUStack 冷卷恢复到新卷并逐项比对，切回原配置，单独指定恢复卷。读回 `v2.2.3 (1cfcbbf)` 和数据库迁移版本 `c4d7e8f9a0b1`。两台 Worker 的 UUID 与备份一致，原 ID 1、2 均有新心跳。原模型、路由、目标 ID 均为 1，权重 100，权限 `authed`。
- 原探针下，两个实例都接到了请求，GPUStack 8/8 成功。MaaS 从备份恢复 9 条计量，匿名请求返回 401，4 次成功新增 4 条，13 条计量标识均唯一。随后经 GPUStack 切换为与 v2.3.1 复测相同的探针镜像 `c0e3328e`，缩至 0 后扩至 2，未绑定设备或 Worker。

### 对照口径

只停止 B 的 Worker 容器，停止完成后等待 39 秒再启动。每笔请求前读取 Worker 和实例状态，使用同一推理密钥向 GPUStack 逻辑模型串行发起相同请求。正常时每次完成后等待 600 毫秒，B 或其实例异常时等待 320 毫秒。首轮上限 105 秒，第二轮上限 180 秒，读到恢复后再观察 6 秒。A 全程采样均就绪。两版请求均与网关日志按前述规则匹配，成功响应的实例标识与最终上游一致。

v2.2.3 的路由更新接口没有新版的健康阈值字段，两轮保持原权重。v2.3.1 使用此前的两轮记录，均已启用评分和较少在途优先，第二轮调整了健康参数。表中分数为连接 B 返回 503 的次数占该阶段请求数。

| 版本与轮次 | 首次读到 B 不可达之前 | B 与实例都不可达 | B 不可达但实例运行 | B 不可达合计 | 整轮 |
| --- | ---: | ---: | ---: | ---: | ---: |
| v2.2.3 第一轮 | 21/45 | 0/173 | 9/23 | 9/196 | 30/241 |
| v2.3.1 第一轮 | 5/55 | 1/150 | 3/37 | 4/187 | 9/242 |
| v2.2.3 第二轮 | 26/55 | 0/148 | 26/83 | 26/231 | 52/296 |
| v2.3.1 第二轮 | 6/55 | 0/136 | 3/51 | 3/187 | 9/252 |

- **按最终上游计算派发。** 在 B 不可达期间，v2.2.3 两轮 427 次中有 51 次最终上游是 B，其中 35 次连接失败，16 次成功。v2.3.1 两轮 374 次中有 7 次最终上游是 B，全部连接失败。其余请求均由 A 成功响应。首派和中间重试可能有额外尝试。
- **恢复窗口。** 旧版第二轮在北京时间 22:25:23.831 读到实例运行，最后一次连接 B 失败在 22:25:42.743。22:25:43.559 起已能收到 B 的成功响应，直到 22:25:55.778 才读到 Worker 就绪。仅统计 503 会漏掉提前派发。
- **采样边界。** 两版首轮都在 Worker 完全恢复前达到 105 秒上限。旧版第一轮另补采 34 次，未并入表格。其中 24 次发生在 B 仍不可达时，8 次连接 B 失败、4 次由 B 成功响应、12 次由 A 成功响应。第二轮均覆盖完整恢复。四轮主样本均按请求 ID 核对，共 1,031 笔。原始记录和校验和仅保存在独立控制面。
- **结束状态。** 保留 v2.2.3 和同版对照探针。两台 Worker 就绪、两实例运行，GPUStack 8/8 成功且两台各处理 4 次，MaaS 4/4 成功，计量由 13 增至 17，匿名请求 401。仅覆盖独立环境的 CPU Mock，未变更准生产环境。
