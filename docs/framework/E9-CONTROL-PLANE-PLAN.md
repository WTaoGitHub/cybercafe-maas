# E9 新 PC 控制平面整改方案

**第 6 批已完成退役与验收。** 普通 Bootstrap 继续提供兼容引导，MaaS / GPUStack 维持 14 个运行容器。worker 56 的注册恢复继续按 E9-INC-001 跟踪。[第 6 批现场记录](../../results/maas-control-plane-batch6-20261203/REPORT.md) · [第 5 批现场记录](../../results/maas-control-plane-batch5-20261203/REPORT.md) · [第 4 批现场记录](../../results/maas-control-plane-batch4-20261203/REPORT.md) · [第 3 批现场与隔离验收](../../results/maas-control-plane-batch3-20261203/REPORT.md) · [第 2 批现场验收及回退](../../results/maas-control-plane-batch2-20261203/REPORT.md) · [第 1 批验收及候选版本](../../results/maas-control-plane-batch1-20261203/REPORT.md) · [原机回退顺序及实测](../../results/maas-control-plane-baseline-20261203/SAME-HOST-ROLLBACK.md) · [逐容器基线](../../results/maas-control-plane-baseline-20261203/REPORT.md) · [五项恢复结果](../../results/maas-control-plane-baseline-20261203/CONTROL-STATE-RESTORE.md) · [E9 / #10](https://github.com/WTaoGitHub/cybercafe-maas/issues/10) · [E8 交互边界](https://github.com/WTaoGitHub/cybercafe-maas/issues/9) · [动态并发准入](https://github.com/WTaoGitHub/cybercafe-maas/issues/60)

**本轮数据范围。** 迁移、验收和回退以控制平面能恢复服务为准。现网业务数据（已有及切换期间新增的客户任务、输入文件、结果、幂等键、收据和用量记录）无需备份、迁移或对账。MaaS 业务库及文件卷可使用与旧版本兼容的批前基线恢复。功能验收用本轮新建的测试请求。服务身份与权限绑定、模型配置、GPUStack 与 worker 身份、引导签发状态、副本调节器未确认写入仍按各批要求恢复和核对。

## 目标服务调用关系

```mermaid
flowchart TB
    Downstream["同机下游业务"]
    Operator["运维客户端"]
    Worker["GPUStack worker / 推理实例"]
    Publisher["受控镜像发布端"]

    subgraph Core["maas-core · 客户任务与派发"]
        Customer["customer-http · 18831 · systemd"]
        Ops["ops-https · 回环 18832"]
        API["api · 任务、权限、结果与计量"]
        Executor["executor · 异步任务"]
        Capacity["capacity-observer · 动态并发额度"]
        DB[("MaaS PostgreSQL · 任务与额度快照")]
        Files[("输入与结果文件卷")]
        Customer --> API
        Ops --> API
        API -->|"任务、文件元数据与计量"| DB
        Executor -->|"领取、提交结果与计量"| DB
        Capacity -->|"按模型池发布额度、代次和有效期"| DB
        DB -->|"同步发送前检查额度"| API
        DB -->|"异步领取时检查、发送前复核额度"| Executor
        API --> Files
        Executor --> Files
    end

    subgraph Observe["maas-ops · 观测与副本调节"]
        Sampler["gpu-uptime-sampler · 在线时长"]
        Daily["gpu-daily-reporter · 事件与日报"]
        Regulator["replica-controller · 期望副本数"]
        State[("调节状态与未确认写入日志")]
        Regulator --> State
    end

    subgraph Native["gpustack-core · 模型运行控制"]
        GS["server · GPUStack、内置网关与自有数据库"]
    end

    subgraph Edge["maas-worker-gateway · worker 入口"]
        Gateway["worker-gateway · 各监听独立鉴权"]
    end

    subgraph Infra["maas-worker-infra · 引导与镜像后端"]
        Diskless["bootstrap-diskless · 无盘节点"]
        Standard["bootstrap-standard · 普通节点，过渡保留"]
        Registry[("registry-store · 镜像存储")]
    end
    Gateway -->|"18841 无盘引导"| Diskless
    Gateway -->|"18840 普通引导"| Standard
    Gateway -->|"18443 仓库鉴权后转发"| Registry

    Downstream --> Customer
    Operator --> Ops
    API -->|"同步推理"| GS
    Executor -->|"异步推理"| GS
    GS -->|"按部署报告实际就绪副本数 ready_replicas"| Capacity
    Sampler -->|"采样"| GS
    Daily -->|"订阅与对账"| GS
    Sampler --> DB
    Daily --> DB
    API -->|"运维暂停与恢复"| State
    Regulator -->|"经授权接口读取状态、更新期望数"| GS
    GS -->|"选卡、部署、路由推理"| Worker
    Worker -->|"注册、获取引导配置、拉取镜像"| Gateway
    Gateway -.->|"worker 关机预告，仅入库记录"| API
    Gateway -->|"18080 原生入口、18444 受信 HTTPS 注册"| GS
    Diskless -->|"经 GPUStack 接口预登记、发证和接续"| GS
    Publisher -->|"受控发布入口"| Gateway
    Worker -->|"按需只读挂载模型权重"| NFS["宿主机 NFS"]
```

## 部署归属与决策

12 月 3 日盘点范围为新 PC 的 MaaS 和 GPUStack。共 27 个容器，16 个运行，11 个已退出。API、执行器和观察器的 Compose 配置文件清单分别有 22、21、20 份。控制目录有 49 个一级目录，其中 26 个仍被运行配置引用。单看目录名、容器名或最后一次业务访问时间无法判定能否删除。第 0 批重新记录实际引用、写入者和回退依赖，私有配置与原始盘点留在受控运维位置。

目标是让每个进程有可追溯的部署定义、版本和唯一启动者。MaaS 持有客户任务、配额、结果和计量。GPUStack 持有模型部署、实例选择、隔离和恢复接单。沿用现有 PostgreSQL、文件卷、Compose、systemd 和 GPUStack 原生模型入口。API 与执行器分别接受请求和领取持久任务，保留独立发布、排空和恢复能力。[原始职责设计](DESIGN.md#3-最小组件与职责) · [项目交互边界](../../AGENTS.md) · [E9 既有任务](ENHANCEMENTS.md#e9生产组件编排优化与maas入口收敛)

| 部署分组 | 目标服务 | 部署与权限 |
| --- | --- | --- |
| `gpustack-core` | `server` | GPUStack Server 含原生模型网关，独占现有数据卷。GPUStack 根据原生状态选择 worker 和模型副本。 |
| `maas-core` | `db`、`api`、`executor`、`capacity-observer`、`customer-http`、`ops-https` | 数据库维护业务账本和额度快照。观察器继续承担既有业务观测。两个代理分别维护业务与运维监听、路径和授权。`customer-http` 保留原 systemd 单元与防火墙策略的启动依赖，其余服务按部署清单管理。 |
| `maas-ops` | `gpu-uptime-sampler`、`gpu-daily-reporter`、`replica-controller` | 在线采样和日报各自只读 GPUStack，写入相应计量记录。调节器持有单独的副本数写授权和持久写入日志。 |
| `maas-worker-infra` | `bootstrap-diskless`、`bootstrap-standard`、`registry-store` | 两种引导各自保留活动发布与信任配置。仓库沿用镜像层、清单和数据卷。 |
| `maas-worker-gateway` | `gateway` | 一个代理接管注册、引导和镜像拉取的监听。入口可独立重载和回退。 |

**并发额度和副本目标是两条控制链。** 调节器调整期望副本数，GPUStack 放置实例并报告实际就绪数。容量观察器按集群和部署绑定模型池，将同一部署的别名归入同一池。各独立模型池的原始并发上限等于该部署的 `ready_replicas` 乘以已验证的每副本额度，默认每副本 1 路。全局原始上限为各池之和。观察器将额度写入带有效期的 PostgreSQL 快照。API 和执行器在自己的派发事务中读取额度并扣除占用。实际可派发量还受运维上限、全局/项目边界、同步预留与执行器本地槽位约束。按单池对照 GPUStack 的 `ready_replicas`、快照代次、原始与有效额度和派发日志，才能区分副本未就绪、人工限额和已占满。[当前并发设计](DYNAMIC-CONCURRENCY-IMPLEMENTATION.md#1-当前设计与实施方案2026-11-27) · [运维上限](../api/DISPATCH-LIMITS.md)

**目标规模先 14 个，满足条件后 13 个。** 计量和调节由两个运行容器拆成三个，增加 1 个。三个 worker 侧代理合成一个，减少 2 个。确认旧服务及恢复流程已解除依赖后停止历史清理器，减少 1 个。两个业务/运维入口仍独立，故为 `16 + 1 − 2 − 1 = 14`。仅在普通 Bootstrap 的旧客户端、母版、恢复流程、监听和发布依赖核对完成并通过退役验收后，再减至 13 个。

## 27 个现有容器逐项去向

处置列描述目标动作。表中的「运行」和「退出」均指 12 月 3 日基线。

| 当前容器 | 基线 | 目标服务或归档 | 用途与处置依据 |
| --- | --- | --- | --- |
| `maas-control-gpustack-observe` | 运行 | `gpustack-core/server` | 实际承担 GPUStack Server 和嵌入网关。固定镜像摘要、启动参数、网络、数据卷与所需扩展，一次仅一个实例使用原状态。 |
| `maas-control-db-1` | 运行 | `maas-core/db` | 保留 MaaS PostgreSQL 服务。核对数据库版本、迁移、挂载和业务服务所需的身份绑定，用新测试任务验证读写。 |
| `maas-control-api-1` | 运行 | `maas-core/api` | 受理任务、同步推理、授权和结果查询。拍平有效配置，保留所有活动模型及业务/运维契约。 |
| `maas-control-executor-1` | 运行 | `maas-core/executor` | 领取、续租和发送异步任务。保留排空、发送前复核、持久结果与幂等结算。 |
| `maas-control-observer-1` | 运行 | `maas-core/capacity-observer` | 保留既有业务健康观测，并从 GPUStack 读取模型就绪数、发布带有效期的额度快照。 |
| `maas-control-e17-sampler-1` | 运行 | `maas-ops/gpu-uptime-sampler` | 采样 GPU 在线时间，核对采样配置和单实例锁，以本轮观测窗口验收。 |
| `maas-control-e17-daily-1` | 运行 | `maas-ops/gpu-daily-reporter`、`maas-ops/replica-controller` | 拆开日报封存与副本调节两个职责，各自保留进度、权限和锁。 |
| `maas-document-history-gc` | 运行 | 待验收后退役 | 旧 M2 文件挂载目录仅见 `.gc-coordinator.lock` 和 `.lifecycle.lock`。核实现役服务及恢复脚本是否还会向旧目录写入或调用清理器，解除依赖后停用。 |
| `maas-control-bootstrap-diskless` | 运行 | `maas-worker-infra/bootstrap-diskless` | 无盘 worker 引导、预登记、发证和接续。保留签名发布、授权记录和状态。 |
| `maas-control-bootstrap` | 运行 | `maas-worker-infra/bootstrap-standard` | 普通 worker 与既有母版使用的独立引导。先纳入部署清单，待客户端与恢复依赖验收后决定退役。 |
| `maas-control-registry-store` | 运行 | `maas-worker-infra/registry-store` | 保存镜像清单和层，沿用原持久数据、回环后端及隔离网络。 |
| `maas-control-registry-tls` | 运行 | `maas-worker-gateway/gateway` | 搬迁仓库 TLS、读写鉴权和发布路径，保留本机调用方及 worker 拉取行为。 |
| `maas-control-worker-edge` | 运行 | `maas-worker-gateway/gateway` | 搬迁普通 GPUStack、普通 Bootstrap 和仓库的 worker 侧监听，逐监听保留来源限制。 |
| `maas-control-worker-edge-diskless` | 运行 | `maas-worker-gateway/gateway` | 搬迁无盘引导及 GPUStack 原生 HTTPS 注册与长连接，外部仍无法访问内部登记接口。 |
| `maas-control-edge` | 运行 | `maas-core/ops-https` | 回环运维 TLS，保留运维认证、探针和对业务路径的拒绝。 |
| `maas-consumer-private` | 运行 | `maas-core/customer-http` | 下游唯一业务 HTTP 入口，保留原 systemd 所有者、网桥策略和路由白名单。 |
| `maas-warm-execution-r1` | 退出 | 热启动试点归档 | 保存试验定义、镜像摘要及验收证据，核实无活动引用后回收容器。 |
| `maas-cold-execution-r1` | 退出 | 冷启动试点归档 | 核对试点执行环境的挂载与复现定义后回收。 |
| `maas-cold-observer-r1` | 退出 | 冷启动试点归档 | 核对试点观测脚本与历史证据后回收。 |
| `maas-cold-executor-r1` | 退出 | 冷启动试点归档 | 核对试点执行器的连接配置和仍在使用它的服务后回收。 |
| `maas-cold-api-r1` | 退出 | 冷启动试点归档 | 核对试点 API 的入口、数据依赖和复现定义后回收。 |
| `maas-document-api-m2` | 退出 | `maas-core/api` | 确认统一入口已接管，核对旧 API 的路由、挂载及回退依赖后回收。 |
| `maas-document-executor-m2` | 退出 | `maas-core/executor` | 确认只有统一执行器在派发，移除恢复流程中启动旧执行器的引用后回收。 |
| `maas-document-api-m2-pre-aeca549` | 退出 | 文档切换回退材料 | 保存旧版本定义和摘要，验证可重建需要的组件后回收。 |
| `maas-control-bootstrap-diskless-before-cfde6d4` | 退出 | 无盘引导回退材料 | 核对重启策略、旧镜像和对应签名发布，验证可重建后回收。 |
| `maas-control-bootstrap-diskless-before-shutdown` | 退出 | 无盘引导回退材料 | 保留当期关机/引导行为的兼容说明、配置与状态恢复方法。 |
| `maas-control-bootstrap-diskless-pre-nfs-20261117` | 退出 | 无盘引导回退材料 | 保留 NFS 切换前的挂载、签名发布与母版兼容信息。 |

宿主机的 NFS、出口限速、下游网桥防火墙及其定时器独立登记。对处于 `failed` 或 `not-found` 的旧单元，先区分仍有单元文件、被其他定时器引用和仅有历史失败记录。对压力采集单元，先核对活动策略、消费者、触发方式与回退需求，再决定停用。任何 VPC 整机关机或重启均由管理员执行。[新 PC 接入与网络边界](../../deploy/maas/NEW-PC-ROLLOUT.md) · [旧文档切换记录](../../results/maas-cutover-apply-20261118/REPORT.md#统一业务入口)

## 第 0–6 批实施与验收

回退范围为同一台新 PC，使用保留的本机镜像、原部署定义、配置、状态卷和入口。按批保存变更前状态、执行记录、验收结果和可恢复版本。若候选将覆盖控制文件或修改表结构，先保留受影响部分的批前副本，或验证旧版本可接续新状态。后一批依赖前一批通过。涉及重建单实例、切换监听或交接原卷写入者时，安排维护窗口，限制新提交，允许已派发请求收尾。记录写入权交接和实际中断时间。回退时停止候选写入者，恢复旧镜像、配置及其兼容基线，再用新的测试请求确认服务可用。

### 第 0 批　冻结现状基线

- **实施**：逐项记录容器 ID、镜像摘要、启动者、重启策略、Compose 有序文件清单、实际挂载、端口及调用方。区分活跃配置、持久状态、秘密引用、测试材料和回退材料。核对数据库、文件卷、容量策略、计量游标、副本控制策略与持久写入日志、两种 Bootstrap 发布、仓库清单、防火墙和 systemd 单元。
- **验收**：27 个容器逐项对应本表。22/21/20 份配置、49 个一级目录与 26 个在用目录的差异均能说明。从既有记录核对入口契约、运维权限、模型就绪数、并发额度、观测和镜像拉取。核实旧服务能在原机接回原卷和入口所需的材料。实际回切、真实请求与受影响 worker 路径的验证留到对应批次。
- **回退**：本批只读；有新部署、挂载来源或控制状态归属不明时，重新取样并更新清单，保留原环境。

### 第 1 批　建立目标目录和发布基线

**已完成。** [四组部署清单](../../deploy/maas/control-plane/README.md)记录现役启动方和原机回退版本。角色移交、新入口和写入切换在后续批次实施。

- **实施**：为四个分组建立版本化部署清单。以 `stacks/` 保存服务定义、`config/` 保存非涉密配置、`secrets/` 按角色保存凭据、`state/` 保存持久状态、`archive/` 保存已验证的历史材料。逐项记录 26 个被引用目录的新旧映射、权限和所有者。用现有服务的最终有效配置拍平覆盖层，记录每个角色实际镜像摘要、业务代码挂载和兼容版本。为每个常驻进程明确唯一启动方，同时记录卷和网络的管理归属。
- **验收**：离线渲染清单，签核命令、镜像、挂载、用户权限、健康检查、原卷标识与重启行为的差异。以同一业务发布基线验 API、执行器、观察器；完成兼容测试后再切换镜像。原目录保留到消费者全部迁走。
- **回退**：撤回候选清单和部署引用即可。现役容器和目录继续使用第 0 批记录。

### 第 2 批　收敛 MaaS 核心和两个入口

- **实施**：先在隔离环境确认新定义指向正确任务库与文件卷，再依次迁移容量观察器、API、执行器。执行器切换前暂停领取，确认旧进程已停止派发，再交接写入权。分别验下游 HTTP 与本机运维 HTTPS。下游代理继续由原 systemd 管理，网桥策略先于业务监听生效；独立配置客户与运维路径白名单。
- **验收**：用新建测试请求实测带认证的同步、异步、下载、幂等和唯一计量，复测无权限调用、运维入口拒绝业务路径、网桥重建后下游可达。选一个模型池，经 GPUStack 的受支持接口观察或安排真实就绪数升、降、到零和恢复；同步记录该池 `ready_replicas`、快照代次和到期时间、有效额度、其他池和全局额度，以及逐笔派发决定。升额后能放行，降额后已发送请求可收尾，零额或快照过期停止新派发。已排队且仍有效的任务可继续等待。已领取但未发的任务在额度不足时归队，恢复时重新授权。用本轮测试尝试验证 `UNKNOWN` 和迟到结果的计量语义。[准入设计与回归](DYNAMIC-CONCURRENCY-IMPLEMENTATION.md) · [业务入口基线](../../deploy/maas/NEW-PC-ROLLOUT.md#方案-c-固定-http-消费者入口)
- **回退**：暂停新增派发，停止候选写入者，恢复旧有效配置、镜像、网络策略和对应管理单元；业务库和文件卷可直接使用兼容的批前基线。确认权限绑定有效，由观察器发布新鲜额度，再用新请求复验同步、异步和计量。现场缺少模型真实升降条件时本批该项保留待验。

### 第 3 批　拆分计量和副本调节器

- **实施**：分别启动在线采样、日报封存和副本调节三个角色，分别授予只读采样、日报写库或指定部署副本数写入权限。旧日报进程同时承载调节协程，交接前核对计量锁和调节器持久状态、策略代次、未确认写入。新调节器先 Observe，再停旧写入者并核对日志，最后按原授权范围恢复 Apply。
- **验收**：在同一测试窗口核对采样、日报封存及查询结果。分别测试重复启动与进程重启；同一角色只有一个活动写入者。核对新调节器观察的实际状态、允许管理的模型、目标副本及写入记录，核实运维暂停和恢复各自生效；用隔离试点完成一次副本变化，读回仅一次预期写入。重启日报不打断调节，控制进程恢复后能对账未确认写入。容量仍以 GPUStack 就绪数更新。
- **回退**：先停止新调节写入，对账未确认操作；停止新计量角色，确认锁释放，使用原日报与采样服务、原策略及持久日志接续，用新的采样窗口验证计量。

### 第 4 批　纳管 GPUStack 和持久服务

GPUStack 已按受控重启方式交接。切换期间冻结新预登记和接续，确认没有在途注册、未确认状态或有效待用许可。56 作为唯一已知异常，保留原 ID 和身份。原容器保留用于原机回退。[第 4 批报告](../../results/maas-control-plane-batch4-20261203/REPORT.md#受控重启交接)

- **实施**：逐一纳管 GPUStack Server、镜像仓库存储与无盘 Bootstrap，普通 Bootstrap 保留兼容。保存镜像摘要、网络、原生数据库、签名材料和服务状态的受控恢复点。先停对应旧写入者，再由新服务接同一持久卷。保持 GPUStack 现役版本和实际扩展组合，保留回环后端及专用后端网络。
- **验收**：先以隔离控制状态依次启动旧定义、候选 Compose 和回退旧定义，核对 worker 身份、模型、路由和副本。现场以“不新增身份异常”为门槛，核对 56 的原状态、其余 worker 身份、签发回执、模型路由和就绪副本。用三个真实免计量探针复验推理，再恢复副本调节与无盘入口。仓库读写授权、无盘验签、计量及既有注册流程的证据见第 4 批报告。56 首次注册恢复和意外重启后的保护单独验收。
- **回退**：逐服务停候选，确认进程退出、原卷写入权释放，再在原机用旧定义接回原卷。仓库先接后端再接原鉴权入口，以读者身份读取固定摘要并复验写入拒绝。若候选写入了不兼容的控制状态，按受控恢复点回退，逐项核对注册身份、授权及未确认操作，避免恢复已失效凭据或重复执行控制写入。两个 GPUStack 实例不得同时写原卷。[引导与镜像发布](../../deploy/maas/NEW-PC-ROLLOUT.md) · [GPUStack 回退证据](../../results/maas-higress-direct-20261111/LIVE-WORKER3.md)

### 第 5 批　合并 worker 侧三个代理

三个原代理的监听已交给 `maas-worker-gateway`。三台现役 worker 经该网关重连，原代理保留为原机回退点。[第 5 批现场与隔离验收](../../results/maas-control-plane-batch5-20261203/REPORT.md)

- **保留关机通知**。无盘 worker 入口继续转发 `POST /maas/internal/worker-shutdown-events`。MaaS 仅记录收到的关机预告，允许漏报，暂不据此自动调低并发上限。
- **已删除旧执行回调代理规则**。PP-OCRv4、OvisOCR3 和 Unlimited-OCR-2 均已停用执行回调。无盘入口的 `POST /maas/internal/pp-ocr-execution` 返回 404。
- **实施**：把普通 worker 入口、无盘 worker 入口和 registry TLS 入口迁入一个网关，每个监听独立声明绑定、来源、路径、TLS 证书、认证和后端。保留普通 GPUStack、普通 Bootstrap、Registry、无盘 Bootstrap、原生 HTTPS 注册五类现役监听；核对本机仓库发布客户端和无盘 worker 长连接。将现网依赖逐项对应 [E8 交互清单](ENHANCEMENTS.md#e8-231-interaction-boundary)，涉及替代接口的监听或调用在 E8 验收通过后再迁。
- **验收**：从受信 worker 验证配置验签、首次注册、重连/接续及长连接；从合法仓库发布与只读身份分别验授权，拒绝匿名读和只读账号写，复验 worker 冷拉固定摘要。核对外部不能访问内部注册、接续和退役接口，非授权网络不能连接受限后端。业务与运维入口独立复验。
- **回退**：将受影响监听恢复至原代理及原鉴权配置，核对入口和证书信任后复验注册、拉镜像与业务探针。若某项 E8 替代仍缺验收，保留原专用代理并暂缓该项合并。

### 第 6 批　退役遗留项并演练恢复

已完成 11 个历史容器的归档重建与回收，停用旧 GC 和压力采样。普通 Bootstrap 继续运行，原机保留第 2–5 批回退容器。[第 6 批报告](../../results/maas-control-plane-batch6-20261203/REPORT.md)

- **实施**：先对历史 GC、普通 Bootstrap、压力采样及失效单元逐项核对所有者、历史用户、旧母版、恢复用途、数据及定时触发关系。先归档再停用。逐个核对 11 个退出容器的镜像、可重建定义、挂载和归档位置后回收。仅移走已经消除引用的旧目录，保留仍在使用的数据库与文件卷挂载、仓库镜像、引导签名材料和控制状态恢复点。
- **验收**：在维护窗口逐项演练原机回退，确认旧定义能用本机镜像接回原卷和监听，再清理该项旧资源。通过原仓库读取固定摘要，并验证签名发布。用新建测试任务核验两个 MaaS 入口、结果读写、单池动态准入和计量。记录每项归档的恢复证据、剩余引用与服务总数。普通 Bootstrap 仍有消费者或恢复用途时维持 14 个；能够证明兼容路径已迁移并通过退役验收时为 13 个。
- **回退**：按存档定义逐项恢复所需服务和监听，原卷保持单写。防止旧执行器与现役执行器同时派发。恢复后用新请求验证查询与下载，并验证普通或无盘注册。缺少可重建证据的容器或目录保留至下一个维护窗口。

每批完成后在 [Issue #10](https://github.com/WTaoGitHub/cybercafe-maas/issues/10) 分别记录本地检查、对应环境实测、回退结果和剩余范围。通过上述验收后再更新相应批次状态。结项时，应能从任一现役容器名找到所属服务、调用方、唯一启动方、持久数据位置，以及已验证的单服务重建和回退步骤。
