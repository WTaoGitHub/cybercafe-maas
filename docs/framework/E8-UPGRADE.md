# GPUStack v2.2.3 → v2.3.1 升级和回退手册

适用范围为 [E8 独立环境](E8-LAB.md)。准生产和生产均未部署。独立环境验证完成后，另行审批真实 GPU 验收和上线窗口。不得重启 VPC 宿主机、操作下游服务或在两套控制面同时登记同一 Worker。

## 1. 冻结版本与基线

| 组件 | 升级前 | E8 候选 |
| --- | --- | --- |
| GPUStack 正式版 | v2.2.3 · `1cfcbbf` | v2.3.1 · `458030e` |
| 登记插件 | 0.4.0 | 0.4.1rc2，仍是候选版 |
| runner / runtime / 网关插件 | 0.1.27.post4 / 0.2.1 / 0.3.0 | 0.1.32.post5 / 0.2.7.post2 / 0.5.1.post2 |
| 数据库迁移版本 | `c4d7e8f9a0b1` | `c8d3e6f1a902` |

1. 在[版本清单](E8-LAB.md#p0-镜像与依赖)中按平台取镜像摘要。E8 候选 Server 的本地镜像 ID 为 `sha256:209b6e1c55ee0aa98835b673acc21cb04cb871d371addc326f9df8a9e643a36d`。标签里的 rc2 指登记插件候选。核查容器内实际包、集群 2 和 `required`，避免误用缺少插件的原版镜像。
2. 导出 GPUStack API 中的集群、Worker ID 与 UUID、模型及修订、路由详情、完整目标、授权和就绪数。记录 MaaS 当前发布修订、队列、运行中和 UNKNOWN、配额及计量基数。将每个模型的 GPUStack 修订和 MaaS 目录修订分别记入变更单，恢复一端不会自动恢复另一端。
3. 暂停新请求与自动扩缩容，停止路由监听，等待在途业务排空。确认旧网关同步器和遗留过滤器的归属。不能确认排空或旧控制权仍在时停止切换。不得清除 UNKNOWN、自动重放或凭关机意向推定执行结束。
4. 同一冻结点备份两库逻辑转储、MaaS 文件卷、配置与密钥、镜像及两台 Worker 独立状态。停写并正常停止 Server 服务后复制整个状态卷。记录原卷和还原卷映射。私有目录限运维人员读取，不向 Git 提交备份或原始日志。

## 2. 在副本上迁移

迁移前按[调节器交接说明](../../deploy/maas/control-plane/stacks/maas-ops/README.md#gpustack-升级时交接调节器)暂停写入并核对未决操作。升级或回退后重新生成与目标版本匹配的缩容证明，先观察容量和部署归属，验证完成后再恢复调节。

下列命令在 E8 控制面工作目录运行。先按环境指定 `BACKUP` 和 `ENV_FILE`。使用独立网络、私有凭据和全新空卷，恢复冷卷时保留数字属主和权限。不得解包到原卷。检查外部卷名、网络与镜像摘要，排除当前 shell 中覆盖环境文件的同名变量。

```sh
(cd "$BACKUP" && sha256sum -c SHA256SUMS)
core=deploy/maas/control-plane/stacks/gpustack-core
server_compose() {
  docker compose -p e8-gpustack --env-file "$ENV_FILE" \
    -f "$core/compose.yaml" -f "$core/compose.enrollment.yaml" \
    -f lab.yaml --profile migration-candidate "$@"
}
server_compose config -q
server_compose config --images
server_compose config --format json | python3 -c 'import json,sys; print(json.load(sys.stdin)["volumes"]["gpustack-state"]["name"])'
```

- 完成人工核对后用 `server_compose up -d --no-deps server` 启动候选，检查实际挂载卷、插件加载、迁移版本、`/version`、`/healthz` 和 `/readyz`。管理 API 必须鉴权。先保留两台旧 Worker，核对新心跳、原 ID、请求、鉴权和计量。
- 逐台切换 Worker，保留各自的身份目录和 TLS 信任。每台就绪后通过逻辑模型验证，另一台保持服务。确认新实例已使用目标运行时。签名配置须和 Server 版本匹配，旧母版不可作为新版自动首启方案。
- 按[发布与补查](../../deploy/gpustack-models/README.md#v231-发布与路由补查)逐组织预览，排除明确要求会话亲和及特殊策略的路由。检查备份后应用，复查原权限、模型绑定、权重 0、scoring、least-load、关闭亲和与 fail_open。重复执行应零写入。确认逻辑入口和 MaaS 均可接单后再发布。监听仅在验证期间运行过，长期运行须另配服务监督。
- 复核两种入口、固定会话、健康目标与回退目标、全部不可用、撤销密钥、文件结果及一次计量。核对失败请求没有多计。缺少逐次派发证据时标记未证实。这里的静态检查和 CPU 探针不能放行真实 GPU。

## 3. 回退与再验证

**停止条件**包括迁移失败、身份或权限漂移、健康探针失败、重复计量、受管请求未排空或注册许可异常。先暂停发布与新请求，保留失败现场、两库和卷副本，记录最后成功阶段。分开处理以下情况。

| 范围 | 操作及复核 |
| --- | --- |
| 单路由 | 停止监听，在原环境用 `--restore` 预览对应备份，再加 `--apply`。漂移则停止。复核原权重、插件、访问策略与目标 ID，按原入口复测。 |
| 单部署 | 在 GPUStack 预览指定修订的差异。确认后恢复生成新修订，核对目标与授权。MaaS 目录另按[模型发布流程](../../deploy/maas/MODEL-ONBOARDING.md)复核。 |
| 版本或数据库 | 停止候选 Server 服务，保留迁移后的卷。将升级前冷卷恢复到另一新空卷，切回旧镜像、插件和匹配的配置及 Worker 状态。MaaS 以同一冻结点恢复数据库及文件，保留切换期新增记录供对账。逻辑备份和冷卷择一恢复对应数据库，不重复灌入。用上节命令重新校验配置并启动。 |
| 无盘克隆 | 仅局域网验证机可按 E5 关机还原首启前快照，复核无本地身份、容器、启动许可或新增凭据。真实 VPC 的关停和快照交由管理员。 |

恢复后回读旧迁移版本、每个 Worker 的原 ID 与新心跳、模型修订、路由与授权。匿名必须拒绝，授权请求须覆盖健康副本，核对计量增量与唯一性。完成未决业务对账再逐步恢复入口。回退验证后若重新进入新版，使用单独保存的新版卷副本。

## 4. 发布前仍需处理的风险

- [E8 #9](https://github.com/WTaoGitHub/cybercafe-maas/issues/9) 两版均有不可达 Worker 接单记录。按决定暂缓处理，仍缺 GPUStack 逐次首派、重试与回退证据。客户如已提交可能执行的请求，不可盲重试。
- [交互边界](ENHANCEMENTS.md#e8-231-interaction-boundary) 中旧维护程序会拒绝新版，并依赖节点 SSH。禁止简单放宽版本检查。需要 GPUStack 可鉴权的排空、终止和恢复证据。现有模型计数与维护标志不足以确认进程退出。旧拓扑预算、版本固定工具的正权重校验也不适用评分路由。
- [E5 #6](https://github.com/WTaoGitHub/cybercafe-maas/issues/6) 需独立 NVIDIA 环境验证真实首启、同卡接续、自动隔离、运行时和挂载边界。PP、Ovis、Unlimited 的模型质量、真实业务负载和多网关最坏撤销时延仍待验。
