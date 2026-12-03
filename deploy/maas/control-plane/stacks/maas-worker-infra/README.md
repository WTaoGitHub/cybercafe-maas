# 仓库后端和无盘 Bootstrap

`maas-worker-infra` 管理仓库后端和无盘 Bootstrap。普通 Bootstrap 保留原启动方。三个 worker 入口代理已交给 `maas-worker-gateway`。原机 `ACTIVE-MAAS-RELEASE.json` 的 `worker_infra` 和 `worker_gateway` 分别登记后端与入口的现役定义和回退点。[后端清单](compose.yaml) · [角色与依赖](services.yaml) · [统一网关](../worker-gateway/README.md)

仓库后端独占原镜像卷，沿用专用网桥和回环端口。验收走原 TLS 代理，读者以固定摘要读取原清单，并验证匿名读取和读者写入被拒。发布者用一次空上传测写入权限，保留 Registry 返回的完整上传地址及查询串，随后取消并确认该上传已清除。

无盘 Bootstrap 使用原镜像、代码挂载、签名发布、签发目录和共享登记密钥。运行后核对两个 Bootstrap 的 TLS、健康和发布签名。首次注册、同卡接续和旧凭据拒绝用专属身份在隔离环境验证，避免改写原 worker 的许可和身份。

## 原机回退

1. 按 `rollback_manifest` 核对对应原容器的 ID、镜像和重启策略。
2. 停候选，确认卷或签发目录已释放，将候选重启策略设为 `no`。恢复该原容器原重启策略后启动。无盘签发目录、签名发布和接续状态沿用切换后的最新有效版本。
3. 从原入口核对健康和授权。仓库重复固定摘要读取及越权拒绝；无盘验证原发布与签名，核对签发和撤销状态，再使用隔离身份复验接续。按实际现役实例更新发布登记。
