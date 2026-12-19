# 计量与副本调节

| 现役服务 | 读写范围 | 排他条件 |
| --- | --- | --- |
| `maas-ops-gpu-uptime-sampler-1` | 用只读凭据从 GPUStack 采样。以 `maas_e17_sampler` 写在线采样和卡的首次观测时间。 | PostgreSQL 会话锁 `842125217` |
| `maas-ops-gpu-daily-reporter-1` | 订阅 GPUStack 事件，以 `maas_e17_reporter` 写日报观测和封存结果。查询端仍由 MaaS API 提供。 | PostgreSQL 会话锁 `842125218` |
| `maas-ops-replica-controller-1` | Observe 只读策略和 GPUStack；Apply 另持获准部署的管理身份、原写前日志和原所有权状态。 | Apply 进程在共享日志目录持有 `regulator.lock` 直到退出 |

从主机受控发布记录的 `maas_ops` 段读取 `project_directory` 为 `STACK`、`env_file` 为 `DEPLOY_ENV`。在旧服务已完成交接的原机上，用以下命令核对现役服务。

```sh
docker compose --env-file "$DEPLOY_ENV" -f "$STACK/compose.yaml" \
  -f "$STACK/compose.apply.yaml" ps
```

仅渲染第一份清单时，调节器启动为 Observe，使用现行策略计算目标。Apply 的挂载与授权只出现在第二份清单中。两个计量进程各挂自己的只读 pgpass 和 GPUStack 只读凭据。限权 SQL 在完成迁移 007、008 并创建两个专用登录角色后，由表所有者执行。原机用仅匹配这两个角色、指定数据库和回环地址的 SCRAM 规则校验密码。[表与列授权](metering-grants.sql) · [两种调节模式的部署配置](compose.apply.yaml)

## GPUStack 升级时交接调节器

独立调节器的策略版本 2 支持 GPUStack v2.2.3 和 v2.3.1。旧事件插件与策略版本 1 仍限原版本。切换前暂停 Apply，核对写前日志没有未决操作，保留日志和所有权状态。遇到未确认写入，先在对应版本读回核对，禁止清空日志或重发。

切换或回退后先用 Observe 核对集群、归属、目标、就绪数、显存声明和可用卡。用[证明生成工具](../../../../../scripts/maas/build_replica_native_proof.py)在控制机核对对应 Server 镜像、评分参数和调节器管理端点，更新私有证明并确认 Apply 容器挂载的是新文件。两个版本不能共用证明。检查单写者、模型授权上限和压力策略，再在授权范围内恢复 Apply。缺少必需的压力样本时保持暂停，不启用历史 SSH 采集。

当资源不足持续 180 秒且有健康副本需要保护时，缺少匹配的删除顺序证明会返回 `native_scale_down_proof_required`。检查实际版本、源码摘要、评分配置及 spread 布局，保留健康副本。参见[独立环境实测](../../../../../docs/framework/E8-LAB.md#e8-regulator-231)。

## v2 调节器跳过单个部署时

部署包含 [#86](https://github.com/WTaoGitHub/cybercafe-maas/issues/86) 修复的版本后，检查调节器状态目录的 `status.json`。出现 `unsupported_placement` 时，按模型 ID 查看原因。首次发现或原因变化时，调节器也会写入警告日志。

- `fixed_gpu` 表示指定了具体 GPU，`fixed_worker` 表示指定了 worker 名称。按[部署规范](../../../../../AGENTS.md#模型部署)核对绑定原因。获准保留绑定的部署也由人工管理副本数。依赖 `worker-name` 的旧冷启动试点不能通过常规调节器自动起副本。
- `unsupported_gpu_count` 表示副本卡数不受支持。自动选卡的单卡部署可用 `gpu_selector: null`，也可设置 `gpu_ids: []` 和 `gpus_per_replica: 1`。普通分组标签仍然生效。
- `gpu_ids_required` 表示已有选卡对象缺少设备列表或列表为 `null`。GPUStack 2.2.3 在零副本时允许保留此配置，扩容时却会[遍历设备列表](https://github.com/gpustack/gpustack/blob/v2.2.3/gpustack/routes/models.py#L474)。需要自动选卡时将列表设为 `[]`，或在无需指定卡数时将整个 `gpu_selector` 设为 `null`。
- `native_scaling_schedule` 表示原生定时调度已启用或配置无法确认。即使原生计划暂停，仍保留其控制权。`unsupported_roles`、`gpu_type_selector` 和 `unsupported_instance` 表示角色、切片、实例布局或排空状态不支持调节。`deployment_transition` 表示部署正在删除、重启或配置尚未生效。
- 调节器保留这些部署的当前目标和资源占用，不主动改写选卡配置。其他部署仍受显存、在途启动数和未确认写入等保护约束。仅在确认模型满足自动调度条件后，通过 GPUStack 修正配置。下次完整观测应不再列出该模型，资源不足导致的 Pending 缩容须重新连续观察 180 秒。

## 交接和原机回退

1. 记录采样和日报锁、新鲜采样、最近封存日期。另存原角色容器 ID、镜像、重启策略、策略摘要、授权模型、暂停代次及待确认日志。先让候选 Observe 报告完整订阅、原生现况和目标，再停旧写入者。
2. 经运维入口暂停调节，确认代次属于本次窗口。把控制 API 的 `pending_write` 和原写前日志对齐。遇到未确认写入，保留日志并等待原生读回，先完成对账。暂停时的控制状态是 `controller_paused`，恢复后才检查 `adopted`。
3. 采样可单独回退。停止候选采样器，确认采样锁释放，按原始记录恢复旧采样器的自动重启设置并启动。核验只有一个采样锁，新的成功采样会话开始推进。
4. 日报与调节一起回退。先停新 Apply，确认长锁释放，保留最新所有权、策略和日志；再停新日报，确认日报锁释放。按受控记录恢复旧 `maas-control-e17-daily-1` 的重启策略，并从原镜像和原挂载启动。旧进程同时承担日报与调节。直接启动它之前，必须确认两个候选都已退出。
5. 从同一个计量窗口复核采样、封存或既有日报查询。核对只存在对应的单一写入者，原生目标及就绪数与入窗时相符。原始状态允许 Apply 时，通过运维入口恢复，确认没有待确认写入、订阅就绪、写入范围匹配。保留以前已暂停的窗口。
6. 更新主机发布记录的相关分组。两个原容器沿用各自原身份，回退服务时无需修改数据库认证或恢复客户数据。如要撤销本批专属数据库身份，先确认没有相关会话或消费者，只撤销本批授权和登录身份，再移除只匹配这两个角色的认证规则并重新加载。批前认证文件保存在受控归档；其他规则此后发生变化时要保留。
