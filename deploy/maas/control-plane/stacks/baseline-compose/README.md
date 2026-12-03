# Compose 运行基线

两份清单共用原项目名 `maas-control`。主清单包含 API、执行器、观察器、数据库和 `e17` profile 下的采样器。每日计量和副本调节进程沿用独立清单，其原始定义只有 `e17-daily` 一个服务。分别渲染两份清单可以保留 daily 原有的启动范围。

| 运行角色 | 在原 Compose 项目中的服务名 | 本次取用的有序配置层数 | Compose 启动依赖 |
|---|---|---:|---|
| API | `api` | 22 | 数据库健康 |
| 执行器 | `executor` | 21 | 数据库健康 |
| 容量观察器 | `observer` | 20 | 数据库健康 |
| 数据库 | `db` | 1 | 无 |
| 采样器 | `e17-sampler` | 1 | API 健康 |
| 每日计量与副本调节 | `e17-daily` | 1 | 独立启动 |

## 离线核对

从本目录运行下列命令。`LEGACY_PROJECT_ENV` 指向包含 `MAAS_DB_PASSWORD` 的原项目受控环境文件。`BASELINE_ENV` 指向批次受控交付里的 `render/baseline.env`，其中保存角色镜像引用、旧卷标识、挂载来源及部署参数。使用未导出同名变量的 shell，防止 shell 环境覆盖文件值。命令安静校验完整配置，数据库连接串留在渲染进程内。

```sh
docker compose --env-file "$LEGACY_PROJECT_ENV" --env-file "$BASELINE_ENV" \
  -f compose.yaml --profile e17 config --quiet
docker compose --env-file "$LEGACY_PROJECT_ENV" --env-file "$BASELINE_ENV" \
  -f compose.daily.yaml config --quiet
```

私有 `render/legacy-sources.json` 按角色记录原始项目目录、配置文件顺序与摘要、镜像 ID 和参数来源。`render/checks.json` 记录原生 Compose 渲染与运行容器的逐项核对。daily 的五项基础镜像环境变量在原清单中显式声明，因此在独立清单中保留。三个业务角色、数据库和采样器继续继承各自镜像的用户配置，daily 显式指定用户。

要核对经批准的统一业务镜像，在主清单后追加覆盖文件。三个业务角色使用指定镜像，保留本地镜像拉取策略，并清除继承的旧构建定义。采样器继续保留自己的构建定义。

```sh
MAAS_BUSINESS_IMAGE="$APPROVED_IMAGE" docker compose \
  --env-file "$LEGACY_PROJECT_ENV" --env-file "$BASELINE_ENV" \
  -f compose.yaml -f compose.business-candidate.yaml --profile e17 config --quiet
```

## 回退

本批只建立发布基线。撤回候选时，将部署引用恢复到 `legacy-sources.json` 记录的对应角色、原项目目录及有序配置列表。现役进程、原卷、挂载目录及启动者仍可继续提供服务。两个清单共享项目名，后续发布按角色在维护窗口内交接，项目整体清理可能连带移除另一份清单中的运行容器。

业务镜像兼容性和候选采用状态以[发布记录](../../config/maas-core/release.yaml)为准。
