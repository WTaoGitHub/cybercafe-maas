# 第 1 批控制目录映射

本表把第 0 批的 26 个在用一级目录对应到候选发布结构。14 个目录仅提供运行挂载，8 个仅出现在 Compose 有序配置中，4 个同时提供两者。其余 23 个目录仍留在原位，其中 1 个被 5 个已退出容器引用。主机单元、母版和回退脚本也可能引用这些目录。[现场基线](../../../results/maas-control-plane-baseline-20261203/REPORT.md#部署定义和目录) · [分批方案](../../../docs/framework/E9-CONTROL-PLANE-PLAN.md)

表中旧目录用逻辑名称标识。受控清单以同一编号登记实际源、逐文件候选路径、挂载读写属性、Compose 层次和文件所有者。12 月 3 日 14:50（北京时间）重新核对了 26 个目录、直接挂载和 Compose 文件的权限，并检查了 13 个配置或发布目录的直属成员。权限列为**现役一级目录**的八进制模式及数字 UID:GID。每个子项保留它自己的所有者和访问方式。

“核心三角色”指 API、执行器和容量观察器。“配置链”表示创建容器时用到了相应 Compose 文件。拍平时分别保留 22、21、20 层的最终效果。原文件及顺序继续作为原机回退材料。[角色配置链基线](../../../results/maas-control-plane-baseline-20261203/REPORT.md#部署定义和目录)

| 旧目录（逻辑名） | 现有消费者与引用 | 候选位置 | 源模式及 UID:GID | 使用和回退约束 | 后续批次 |
| --- | --- | --- | --- | --- | --- |
| D01 无盘引导、原生登记与无盘入口 | 挂载 GPUStack Server、无盘 Bootstrap、无盘入口 | `state/bootstrap-diskless/`<br>`secrets/bootstrap-diskless-publisher/`<br>`secrets/native-worker-enrollment/`<br>`secrets/diskless-tls/`<br>`config/maas-worker-infra/worker-gateway/`<br>`archive/bootstrap-diskless-restricted/` | `0700 0:0` | 签名发布与签发/接续状态各保留原数据，发布签名、原生登记共享密钥、TLS 和母版材料分别受限。 | 4、5 |
| D02 普通引导 | 挂载 普通 Bootstrap | `state/bootstrap-standard/`<br>`secrets/bootstrap-standard-publisher/`<br>`secrets/bootstrap-standard-tls/`<br>`archive/bootstrap-standard-restricted/` | `0700 0:0` | 保留独立签名发布、发布工具身份和母版材料，保留普通引导兼容路径。 | 4、6 |
| D03 三模型观察器覆盖 | 配置链 核心三角色 | `stacks/maas-core/` | `0700 0:0` | 按创建标签计入三角色的有序清单，保留覆盖顺序。 | 2 |
| D04 客户入口 | 挂载 客户入口 | `config/maas-core/customer-http/` | `0755 0:0` | 区分 Nginx 路由、宿主机策略同步脚本和 systemd 启动方，保持网桥策略先于监听。 | 2 |
| D05 无盘执行凭据 | 挂载 无盘 Bootstrap | `secrets/bootstrap-execution/` | `0700 10001:10001` | 保留无盘服务的现役可写挂载，只按 E8 与实际签发/撤销验收处置。 | 4、5 |
| D06 交付覆盖与无盘服务代码 | 挂载 无盘 Bootstrap，配置链 核心三角色 | `stacks/maas-core/`<br>`stacks/maas-worker-infra/bootstrap-diskless/` | `0700 0:0` | Compose 属于三个核心角色，无盘服务另有只读 Python 代码挂载，逐角色固定版本。 | 2、4 |
| D07 保护范围覆盖 | 配置链 核心三角色 | `stacks/maas-core/` | `0700 0:0` | 保留控制和保护两份覆盖层的各自顺序。 | 2 |
| D08 自动容量覆盖 | 配置链 核心三角色 | `stacks/maas-core/` | `0700 0:0` | 保存原层，按三个核心角色分别渲染。 | 2 |
| D09 容量覆盖与三模型身份绑定 | 挂载 核心三角色，配置链 核心三角色 | `stacks/maas-core/`<br>`secrets/maas-bindings/` | `0700 0:0` | 配置层拍平，实际绑定文件单独受控，保留现有容器路径和读权限。 | 2 |
| D10 显存容量覆盖 | 配置链 核心三角色 | `stacks/maas-core/` | `0700 0:0` | 保留三角色现行配置顺序。 | 2 |
| D11 运维额度凭据 | 挂载 API | `secrets/dispatch-limits-operator/` | `0700 0:0` | 只读提供给 API，保持与普通推理、调节管理权限分离。 | 2 |
| D12 副本策略、授权和控制日志 | 挂载 API、原日报（兼调节） | `config/maas-ops/replica-controller/`<br>`state/replica-controller/`<br>`secrets/replica-control-operator/` | `0700 0:0` | 策略和缩容证明只读，API 写所有权状态，原日报写调节日志，交接时对账所有权及未确认写入。 | 2、3 |
| D13 PP 回执覆盖 | 配置链 核心三角色 | `stacks/maas-core/` | `0700 0:0` | 承接原覆盖层，按三个核心角色复核生效配置。 | 2 |
| D14 OCR 健康探针样本 | 挂载 核心三角色 | `config/maas-core/probes/` | `0755 0:0` | 保留三角色的只读样本挂载和容器目标路径。 | 2 |
| D15 镜像仓库鉴权入口 | 挂载 仓库 TLS 代理 | `config/maas-worker-infra/worker-gateway/`<br>`secrets/registry-http-auth/` | `0700 0:0` | 拆分代理配置与读写口令校验文件。保留三个校验文件的角色及现行权限，仓库数据使用原独立卷。 | 4、5 |
| D16 MaaS 版本发布与容量输入 | 挂载 核心三角色，配置链 核心三角色 | `stacks/maas-core/`<br>`config/maas-core/capacity/` | `0700 0:0` | 各核心角色各自保留覆盖链，模型目录及容量策略为共享只读输入，保留角色独立版本。 | 2 |
| D17 GPUStack 副本策略 | 挂载 GPUStack Server | `config/gpustack-core/replica/` | `0700 0:0` | 由现役 GPUStack 只读挂载，保留原生扩展实际使用的策略与服务版本。 | 4 |
| D18 副本管理凭据 | 挂载 原日报（兼调节） | `secrets/replica-management/` | `0700 0:0` | 原日报仅通过其调节职责消费，拆分后仅授权调节器，切回前交还写入权。 | 3 |
| D19 副本权重覆盖 | 配置链 原日报（兼调节） | `stacks/maas-ops/` | `0700 0:0` | 保留原日报的控制器覆盖，拆分后的调节参数只给调节器。 | 3 |
| D20 业务角色共享凭据目录 | 挂载 核心三角色、原日报（兼调节）、在线采样 | `secrets/maas-bindings/`<br>`secrets/maas-auth/`<br>`secrets/maas-inference/`<br>`secrets/gpustack-observer/`<br>`secrets/shutdown-event-receiver/`<br>`secrets/legacy-witness/` | `0700 10001:10001` | 分别核对身份绑定、生成凭据指纹的密钥、推理、GPUStack 观测、关机通知及旧试点材料，保留真实消费方的只读挂载。 | 2、3 |
| D21 关机预告覆盖与发送端凭据 | 挂载 无盘 Bootstrap，配置链 核心三角色 | `stacks/maas-core/`<br>`secrets/shutdown-event-sender/` | `0700 0:0` | 配置层由核心角色引用，无盘发送端凭据独立受控，与 API 验证端保持配对。 | 2、4、5 |
| D22 统一任务入口覆盖 | 配置链 核心三角色 | `stacks/maas-core/` | `0700 0:0` | 按三角色保留统一任务接口对应的发布层。 | 2 |
| D23 三模型注册覆盖 | 配置链 核心三角色 | `stacks/maas-core/` | `0700 0:0` | 保留三角色加入三模型时的发布层。 | 2 |
| D24 运维与仓库入口 TLS | 挂载 仓库 TLS 代理、运维入口 | `secrets/ops-registry-tls/` | `0700 0:0` | 两个现役入口共享证书与私钥。原机保留同一信任来源，逐监听回验。 | 2、5 |
| D25 旧文档 M2 | 挂载 历史 GC | `state/document-history-gc/`<br>`secrets/document-history-gc/`<br>`config/maas-core/document-history-gc/` | `0700 0:0` | 活动 GC 仍以可写方式挂载历史文档目录、只读挂载旧模型目录与凭据。保留至确认调用、写入者和回退用途均解除。 | 6 |
| D26 普通 worker 入口 | 挂载 普通 worker 入口 | `config/maas-worker-infra/worker-gateway/` | `0700 0:0` | 保留来源限制、目标后端及原代理定义，只在五路监听和 E8 验收通过后切换。 | 5 |

## 共享挂载与权限

- **发布者与运行者。** 两种 Bootstrap 的发布树均含服务 UID 10001 持有的活动指针及受限发布内容，发布锁由 root 持有。无盘的原生登记密钥由 Bootstrap 和 GPUStack 只读共享，批准、签发和接续记录在独立可写目录。发布私钥和母版交付材料仅供发布者取用，含凭据的已签名发布需保留受控访问。
- **入口与角色。** 运维入口与仓库前端共享现行 TLS 材料。仓库三个密码校验文件在受限父目录中，父目录和文件的组合权限都要保留。无盘引导和无盘网关另有共享 TLS 目录，其中私钥归服务 UID 10001。业务角色的整目录挂载与实际使用权限分别记录，访问一个共同目录不表示某角色需要其中每项凭据。
- **调节器。** API 只读查看日志目录，同时读写其所有权状态子目录。原日报可写调节日志。两者引用同一份状态，拆分后仍按职责授权并对账。旧历史 GC 的原文档挂载保留写权限，须查明数据库记录、写入者和恢复引用后才能退役。
- **命名卷。** 四个现有命名卷独立于这 26 个一级目录。MaaS 数据库、GPUStack 状态和仓库数据各有一个运行容器挂载，MaaS 文件卷由核心三角色共同挂载。`state/` 标明持久状态的服务归属，切换部署时仍使用原卷标识和原有共享关系。

## 同机核验与回退

本批只建立映射和候选清单。控制根部的配置文件、根外代码发布、systemd 单元和独立挂载仍以逐服务清单为准。混合目录按表内用途分流，保留容器内原路径、读写标识、文件所有者和受限父目录的可访问性，历史文件留在原位。后续批次在切换每个服务前复核仍使用该路径的进程、发布者和写入者。撤回本批候选时，继续使用现役目录、原镜像和有序配置。若后续批次已经切换，先停候选写入者，核对写入权与最新状态，再恢复旧启动方并做该服务的功能探针。[原机回退要求](../../../docs/framework/E9-CONTROL-PLANE-PLAN.md)
