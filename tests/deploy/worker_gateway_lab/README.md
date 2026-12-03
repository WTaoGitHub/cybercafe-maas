# 统一 worker 网关隔离联测

使用与现场版本相同的 GPUStack 和 Nginx。GPUStack 测试容器只使用 `--network none`、专属 PostgreSQL 卷和挂载到 `/run/e9-b5` 的私有测试目录。Nginx 容器加入同一测试网络命名空间，且不发布主机端口。使用 `LabOnly-` 开头的合成管理员口令、合成登记密钥 `/run/e9-b5/enrollment.key`，启用集群 1 的 `required` 接续检查。GPUStack 禁用内嵌 worker，嵌入式网关为 18080，管理 API 为 30080。

用 [render.py](../../../deploy/maas/control-plane/stacks/worker-gateway/render.py) 渲染配置，worker 监听使用 `127.0.0.2`。所有测试 ACL 允许源 `127.0.0.1/32`，包括 Nginx TLS 目录中的 `clients.conf`。在测试副本中把普通 HTTP 监听从 18080 改为 28080，并把两个仓库入口及其相互转发从 18443 改为 28443，避开 GPUStack 内部监听。原生 HTTPS 仍为 18444。

合成证书须包含 `127.0.0.1` 和 `127.0.0.2` 的 IP SAN，放在测试目录 `tls/tls.crt` 和 `tls/tls.key`，同内容分别复制为仓库 TLS 的 `server.crt` 和 `server.key`。合成读者和发布者口令分别放在测试目录的 `auth/reader.password`、`auth/publisher.password`，并创建 Nginx 可读取的 `readers.htpasswd` 与 `publisher.htpasswd`。Nginx 按现役挂载目标读取这两组 TLS 材料和鉴权文件。

在 GPUStack 测试容器中把两个脚本与 [verify_p1.py](../../../plugins/gpustack-worker-enrollment/verify_p1.py) 放到 `/run/e9-b5`，先运行 `python -B /run/e9-b5/upstreams.py`，再在另一条容器命令中运行 `python -B /run/e9-b5/verify_gateway.py`。测试核对六个监听、允许和拒绝的来源、仓库角色、关机通知及旧回调、首次注册、同卡接续、旧许可和凭据拒绝，以及两次 WebSocket 连接。脚本仅在独立测试卷上模拟旧 worker 离线。结束后移除两只测试容器、专属卷及测试目录。
