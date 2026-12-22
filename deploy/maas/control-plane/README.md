# MaaS 控制平面部署清单

这份清单用于在原机分批整理服务。第 1 批建立部署定义、统一业务镜像候选和回退版本。第 2 批已将容量观察器、API、执行器及运维 HTTPS 交给独立的 maas-core 项目，数据库与客户入口沿用原启动方。第 3 批已将计量和副本调节拆成三个独立角色。[第 3 批现场验收](../../../results/maas-control-plane-batch3-20261203/REPORT.md) · [现役启动与回退](stacks/maas-core/README.md) · [第 2 批现场验收](../../../results/maas-control-plane-batch2-20261203/REPORT.md) · [已采纳方案](../../../docs/framework/E9-CONTROL-PLANE-PLAN.md) · [第 1 批验收](../../../results/maas-control-plane-batch1-20261203/REPORT.md)

| 分组 | 目标角色 | 从哪里查启动方、权限及回退 |
| --- | --- | --- |
| GPUStack | Server 和原生网关由 `gpustack-core` 启动，继续使用原状态卷。 | [gpustack-core](stacks/gpustack-core/services.yaml) · [受控切换与回退](../../../results/maas-control-plane-batch4-20261203/REPORT.md#受控重启交接) |
| MaaS 核心 | API、执行器、容量观察器、PostgreSQL、客户入口、运维入口。客户入口沿用 systemd。 | [maas-core](stacks/maas-core/services.yaml) |
| 观测与调节 | 在线采样、日报、副本调节各有独立进程和写入锁。 | [maas-ops](stacks/maas-ops/README.md) |
| worker 基础服务 | 普通引导、无盘引导和镜像仓库后端。 | [maas-worker-infra](stacks/maas-worker-infra/README.md) |
| worker 入口 | 一个代理接管普通、无盘和仓库 TLS 三组监听。 | [maas-worker-gateway](stacks/worker-gateway/README.md) |

各组 `services.yaml` 记录现役容器到目标角色的对应关系。需要渲染第 0 批六个 Compose 角色的原始有效配置时使用 [baseline-compose](stacks/baseline-compose/README.md)。[第 1 批发布锁定清单](config/maas-core/release.yaml)保留当时的镜像和回退版本，仅用于历史核对。

第 6 批收尾后，14 个运行容器的职责、启动方和回退入口见[现役清单](../../../results/maas-control-plane-batch6-20261203/REPORT.md#现役-14-个容器)。已回收的历史容器可从[原机归档](archive/README.md)重建。

`config/` 保存可公开的部署配置和构建材料。`secrets/<role>/` 和 `state/<service>/` 是部署侧目录，实际值保存在受控位置。候选的本机目录映射已建在运维工作区，第 1 批保留生产路径、权限和原命名卷。将 26 个源目录中的某一项迁走时，逐项核对源所有者、读写者、容器目标路径及其对应批次。[26 项目录映射](DIRECTORIES.md) · [原机归档与回退](archive/README.md)

## 核验业务镜像

### E18 隔离候选

[增量 Dockerfile](config/maas-core/Dockerfile)依赖已经包含 Chat、Responses、模型名称和能力快照模块的基座。第 1 批 E9 基座缺少这些文件，不能用于此候选。在准生产主机的独立测试目录中验证镜像，禁止覆盖现役标签。以下命令需先指定已审查的 `RELEASE_COMMIT` 和本次独占的 `TEST_IMAGE`。只传入 Dockerfile 和受版本控制的业务包。

```bash
set -euo pipefail
base=cybercafe-maas-control:q4out151-3ad22bd4
test "$(docker image inspect "$base" --format '{{.Id}}')" = \
  sha256:2dd69d4e0f98363586689605eb56d927eda83e067f5f595b5c56a0c910296a8c
git archive --format=tar.gz "${RELEASE_COMMIT:?}" \
  deploy/maas/control-plane/config/maas-core/Dockerfile maas_platform | \
  docker build --platform linux/amd64 --pull=false --network=none \
    -f deploy/maas/control-plane/config/maas-core/Dockerfile -t "${TEST_IMAGE:?}" -
```

隔离对照可用 `--build-arg MAAS_BASE_IMAGE=...` 指定同一依赖下补齐原版源码的镜像。两版分别逐文件核对 `maas_platform` 与对应提交，包括迁移脚本。若有新增差异，更新构建清单并重新验证。用对应版本的模型目录、名称记录和能力快照启动实际工厂，回退时成组还原。构建时的导入检查不能代替启动、健康和探针验证。

### 历史 E9 核对

第 1 批归档包位于受控目录 `.maas/e9-batch1-20261203/release/maas-business-linux-amd64.tar.gz`。按[历史锁定清单](config/maas-core/release.yaml)核对归档、平台和镜像摘要。复建该批次时使用该批次提交中的 Dockerfile 和文件清单。

使用一次性 PostgreSQL 数据库运行[兼容用例](config/maas-core/compatibility-tests.txt)。测试夹具会重建该测试数据库的 schema。工作目录需包含仓库的测试与样例，产品模块从候选镜像的 `/app` 导入。交接前再核对容量观察器已发布新鲜额度、只有一个执行器派发、客户和运维入口权限正确。第 2 批的现役容器、旧容器和回切顺序见[原机回退手册](stacks/maas-core/README.md#原机回退)。
