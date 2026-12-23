# 新 PC 的 MaaS 核心

`maas-core` 项目管理容量观察器、API、执行器和本机运维 HTTPS 代理。客户 HTTP 入口由 `maas-consumer-private.service` 拉起，依赖网桥策略单元。PostgreSQL 由原 `maas-control` 项目的 `db` 管理，独占原数据库卷。核心三角色使用外部制品卷。从主机的 `ACTIVE-MAAS-RELEASE.json` 核对部署位置、当前制品与回退记录。按运行实例的 Compose 标签核对实际清单和环境文件顺序，切换前留存完整引用。历史批次的文件数量不能用于重建现役。[Compose 清单](compose.yaml) · [镜像及原版本](../../config/maas-core/release.yaml)

## 运行与依赖

从发布记录的 `capacity_admission` 段读取 `project_directory` 为 `STACK`，从 `env_files` 依次取出 `DB_ENV` 和 `DEPLOY_ENV`。前者由原机保管数据库连接参数，后者保存发布镜像、配置和挂载引用。查看有效服务与运行实例可执行以下命令。

```sh
core() {
  docker compose --env-file "$DB_ENV" --env-file "$DEPLOY_ENV" \
    -f "$STACK/compose.yaml" "$@"
}
core config --quiet
core ps
docker inspect -f '{{.State.Health.Status}}' maas-control-db-1
systemctl is-active maas-consumer-private.service maas-consumer-private-policy.timer
```

数据库健康后才交接应用。保留原文件卷名称、容器内路径和读写模式。发布根目录中的配置、密钥与状态引用指向主机原持有者，同一个发证文件、TLS 目录和调节日志各自只有一个权威来源。原子替换单文件配置后，要重建使用该单文件挂载的角色并核对其读取的内容。当前业务角色仍共享原业务凭据目录；轮换或拆细这个目录时要核对尚在使用它的采样、日报和回退版本。

## 原机回退

| 候选角色 | 受控回退清单登记的旧容器 | 交接边界 |
| --- | --- | --- |
| `maas-core-capacity-observer-1` | `maas-control-observer-1` | 同一时刻仅一个观察器发布额度。旧观察器启动后等待一次由它产生的新鲜快照。 |
| `maas-core-api-1` | `maas-control-api-1` | 新旧 API 共用同一回环端口。接回后校验健康、两个入口的授权和实际任务提交。 |
| `maas-core-executor-1` | `maas-control-executor-1` | 暂停领取并排空，再停新、启旧。核对现役执行器恰为一个。 |
| `maas-core-ops-https-1` | `maas-control-edge` | 接回原 TLS 材料与运维白名单；用受信证书验证授权查询成功、业务路径返回 404。 |

1. 逐个核对 `rollback_manifest` 中的旧容器 ID、镜像和原重启策略。客户代理和数据库各自由原启动方持有。先读取维护状态；若已有其他人持有的暂停，保留其所有权。
2. 在仍可运行的 API 或执行器中执行 `python -m maas_platform.cli pause --reason "$WINDOW"`。核对维护代次、有效派发槽和运行任务。已发送请求收尾，未发送任务归队。历史 `UNKNOWN` 按原账本保留。
3. 整批回退时，先停候选执行器，再停候选 API、观察器和受影响的运维入口。给执行器保留 120 秒优雅停止时间。确认实例已退出并将其 Docker 重启策略设为 `no`。按清单恢复旧容器的原重启策略，依次启动旧观察器、API、执行器和运维入口。单角色回退只交接受影响角色。
4. 用原任务库和文件卷核对权限绑定、观察器新代次及有效期、API 健康、单一执行器和入口边界。本批使用批前已应用的 25 项迁移。恢复派发使用 `python -m maas_platform.cli resume --credential-id "$PROBE_ID" --probe-image "$PROBE_IMAGE"`，以受控测试身份和容器内样图验证三个模型。
5. 从真实下游发新同步和异步请求，核对下载及一次计量。按实际回退角色更新主机发布记录；其余分组若在此后另有变更，要保留其最新登记。旧项目中的计量角色继续按各自独立清单和 `--no-deps` 操作，避免连带启动已交接的旧 API。
