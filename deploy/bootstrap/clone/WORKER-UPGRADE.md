# 无盘 Worker 原地升级

适用于集群 2 已登记、单 GPU、原生 Docker 的无盘 Worker。使用受控运维会话在目标节点运行 [maintenance.py](../../../maas_bootstrap/maintenance.py)，独立于开机引导和 MaaS 请求路径。只替换一个 Worker 容器，保留 GPU、Worker ID、数据挂载、VPC 和 Docker 服务。需要排空该卡，模型运行会中断。

GPUStack 2.3.1 启动时会重新注册。集群 2 插件拒绝重放旧许可和用旧 Worker 令牌注册。运维人员须通过 [人工接续](../../../maas_bootstrap/enrollment.py) 签发新许可。服务端校验上次会话、离线心跳及旧连接，接续后原生 UUID、令牌和会话 ID 会轮换。禁止清空身份、复用开机许可、伪造开机 ID 或让 MaaS 通过 SSH 控制节点。

## 切换前

1. 确认 Server 已升级。按[私仓发布流程](README.md#worker-image-pull)准备原生 Worker 镜像。为原母版单独发布维护配置，标识为原 `image_id` 加 `-maintenance-` 和版本标记。只改变兼容标识、修订、版本、镜像和拉取策略，保留原发布。该流程拒绝同时更换引导代码、挂载、登记材料或旧式运行时补丁。准备与回退 Server 匹配的签名版本。
2. 在 GPUStack 启用目标 Worker 维护，写入本次唯一维护说明。核对在途业务、调节器和模型基线，通过 GPUStack 排空模型、从节点及缓存实例。保留其他节点的调度。无法确认时停止。
3. 通过受控运维通道交付同一已审查提交的 `maas_bootstrap/` 到节点私有临时目录。以 root 在其父目录执行。独立核对目标主机、开机 ID、完整容器 ID、GPU UUID 和上次会话。下列 Bash 变量由变更记录提供，操作名在本次开机内唯一。

```bash
args=(--operation "$OP" --hostname "$HOST" --boot-id "$BOOT" --container-id "$CONTAINER"
      --worker-id "$WORKER" --gpu "$GPU" --revision "$REVISION"
      --maintenance-message "$MESSAGE" --target-image-id "$PROFILE")
python3 -B -m maas_bootstrap.maintenance check "${args[@]}"
```

预检会按签名缓存目标镜像。看到 `PREFLIGHT_OK` 后核对镜像摘要。确认业务仍已排空，再执行下列命令。

```bash
python3 -B -m maas_bootstrap.maintenance stop "${args[@]}"
```

## 人工接续

1. 检查 `STOPPED_WAIT_FOR_OFFLINE`、旧容器退出、最后心跳和 `state_dir/upgrade-$OP/operation.json`。维护标记优先于离线状态。等心跳超过 Server 宽限期，再次核对维护归属和排空状态，用 GPUStack 管理 API 解除本次维护。确认 `not_ready` 且心跳未更新。若旧连接仍在或状态异常，停止。
2. 控制端按 [人工许可流程](README.md#无盘-gpu-接续试点)运行 `python3 -B -m maas_bootstrap.enrollment`，必须指定 `--worker-id`、`--previous-session-id`、`--fence-receipt`，使用此次真实退出证据和新发布范围。许可输出文件仅授权操作人可读。通过加密通道把许可交给已核验的同一节点，禁止放进命令参数、日志或开机自动申请路径。

```bash
python3 -B -m maas_bootstrap.maintenance start "${args[@]}" < "$PRIVATE_GRANT"
```

3. 收到 `REGISTERED_VERIFY_CONTROL_PLANE` 后，通过 GPUStack 查原 ID、同卡、版本、标签、新心跳和 Ready。核对开机 ID 和 Docker 主进程未变。按原基线恢复副本，通过 GPUStack 逻辑入口推理，并经实例日志确认实际命中。清理许可文件和本次临时源码。保留受保护的接续记录和停止的旧容器，待回退期结束后另行处置。

## 异常和回退

预检失败不停止原容器。停止后若许可交付或注册结果未知，核对控制端授权记录、GPUStack 和本机操作记录，禁止盲目重复签发。新许可签发会撤销旧会话，旧容器仅保留作配置核对，不能直接启动它回退。回退需要匹配版本的 Server 与签名镜像，重新排空、确认离线，并从服务端最后一次实际会话进行人工接续。该工具不执行 Server 回退，不处理首次注册失败后的强制恢复。默认开机配置仍由原快照决定。再次替换前须审查上次备份容器及对应签名配置。
