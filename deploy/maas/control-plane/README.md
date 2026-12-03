# MaaS 控制平面部署清单

这份清单用于在原机分批整理服务。第 1 批建立部署定义、统一业务镜像候选和回退版本。第 2 批已将容量观察器、API、执行器及运维 HTTPS 交给独立的 maas-core 项目，数据库与客户入口沿用原启动方。第 3 批已将计量和副本调节拆成三个独立角色。[第 3 批现场验收](../../../results/maas-control-plane-batch3-20261203/REPORT.md) · [现役启动与回退](stacks/maas-core/README.md) · [第 2 批现场验收](../../../results/maas-control-plane-batch2-20261203/REPORT.md) · [已采纳方案](../../../docs/framework/E9-CONTROL-PLANE-PLAN.md) · [第 1 批验收](../../../results/maas-control-plane-batch1-20261203/REPORT.md)

| 分组 | 目标角色 | 从哪里查启动方、权限及回退 |
| --- | --- | --- |
| GPUStack | Server 和原生网关由 `gpustack-core` 启动，继续使用原状态卷。 | [gpustack-core](stacks/gpustack-core/services.yaml) · [受控切换与回退](../../../results/maas-control-plane-batch4-20261203/REPORT.md#受控重启交接) |
| MaaS 核心 | API、执行器、容量观察器、PostgreSQL、客户入口、运维入口。客户入口沿用 systemd。 | [maas-core](stacks/maas-core/services.yaml) |
| 观测与调节 | 在线采样、日报、副本调节各有独立进程和写入锁。 | [maas-ops](stacks/maas-ops/README.md) |
| worker 基础服务 | 普通引导、无盘引导和镜像仓库后端。 | [maas-worker-infra](stacks/maas-worker-infra/README.md) |
| worker 入口 | 一个代理接管普通、无盘和仓库 TLS 三组监听。 | [maas-worker-gateway](stacks/worker-gateway/README.md) |

各组 `services.yaml` 记录现役容器到目标角色的对应关系。需要渲染第 0 批六个 Compose 角色的原始有效配置时使用 [baseline-compose](stacks/baseline-compose/README.md)。通过 `config/maas-core/` 中的[发布锁定清单](config/maas-core/release.yaml)选择统一候选或各角色的原版本。

第 6 批收尾后，14 个运行容器的职责、启动方和回退入口见[现役清单](../../../results/maas-control-plane-batch6-20261203/REPORT.md#现役-14-个容器)。已回收的历史容器可从[原机归档](archive/README.md)重建。

`config/` 保存可公开的部署配置和构建材料。`secrets/<role>/` 和 `state/<service>/` 是部署侧目录，实际值保存在受控位置。候选的本机目录映射已建在运维工作区，第 1 批保留生产路径、权限和原命名卷。将 26 个源目录中的某一项迁走时，逐项核对源所有者、读写者、容器目标路径及其对应批次。[26 项目录映射](DIRECTORIES.md) · [原机归档与回退](archive/README.md)

## 核验业务镜像

上机交接前，用同一 `linux/amd64` 候选验证三个角色。候选以锁定的 API 镜像为基座，保留执行器的发送记录和观察器的额度发布记录。两个 Python 文件分别与原运行角色中的文件逐字节相同。

交付包位于受控目录 `.maas/e9-batch1-20261203/release/maas-business-linux-amd64.tar.gz`。先与发布锁定清单中的 SHA-256 比对，再在隔离 Docker 环境导入并核对镜像配置摘要与平台。需要从源复建时，先装入锁定的 API 基座并核对平台与配置摘要，再从本次发布提交构建。以下命令仅发送 Dockerfile 和两个产品文件。

```sh
git archive --format=tar.gz "$RELEASE_COMMIT" \
  deploy/maas/control-plane/config/maas-core/Dockerfile \
  maas_platform/capacity_observe.py maas_platform/ocr_connector.py | \
  docker build --platform linux/amd64 --pull=false --network=none \
    -f deploy/maas/control-plane/config/maas-core/Dockerfile \
    -t cybercafe-maas-control:e9-b1-unified-20261203 -
```

使用一次性 PostgreSQL 数据库运行[兼容用例](config/maas-core/compatibility-tests.txt)。测试夹具会重建该测试数据库的 schema。工作目录需包含仓库的测试与样例，产品模块从候选镜像的 `/app` 导入。交接前再核对容量观察器已发布新鲜额度、只有一个执行器派发、客户和运维入口权限正确。第 2 批的现役容器、旧容器和回切顺序见[原机回退手册](stacks/maas-core/README.md#原机回退)。
