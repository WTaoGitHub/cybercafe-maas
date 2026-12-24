# Worker 入口网关

`maas-worker-gateway` 用一个 Nginx 服务接管原普通 worker 代理、无盘 worker 代理和仓库 TLS 代理。宿主地址、客户端网段、TLS、读写账户和上游端口沿用现役设置。证书和密码文件只读挂载。服务不持有仓库卷，也不向客户端开放三个内部登记、接续和退役接口。

| 监听组 | 监听 | 上游或用途 |
| --- | --- | --- |
| ordinary | worker 网地址的 18080、18840、18443 | GPUStack HTTP、普通 Bootstrap TLS 透传、转发到仓库 TLS |
| diskless | worker 网地址的 18444、18841 | GPUStack 原生 HTTPS 和 WebSocket、无盘 Bootstrap TLS 透传。保留签名关机预告。 |
| registry | 127.0.0.1:18443 | TLS、分别校验读者和发布者，转发到仓库后端 |

新 PC 的五个 worker 入口仅允许 `10.222.0.0/21` 和 `10.11.31.0/24`，与[模型 NFS](../../../../bootstrap/nfs-server/README.md)一致。执行 `render.py` 时用 `--worker-address` 指定监听地址。`--ordinary-http-clients`、`--ordinary-stream-clients`、`--diskless-stream-clients` 每项均传两次，每次传一个网段。无盘 HTTPS 单独读取现役证书目录的 `clients.conf`，也要写入这两个网段。18443 和 18840 共用普通 TCP 来源名单，无需单独放行。回环仓库入口保持本机访问。

启动时使用主机发布登记中 `worker_gateway` 的 Compose 文件、有序环境文件和原容器回退清单。渲染目录和回退材料保存在受控发布路径。

## 切换和原机回退

1. 保留三个原容器、镜像和挂载。逐组核对监听、来源、证书和上游。先交接本机仓库 TLS，再交接普通入口，最后交接无盘入口。每组先停用原容器自动重启，再停止旧监听。对无盘入口先发送 `QUIT` 关闭旧监听，保留已建立的连接，直至新监听通过验收。
2. 每组把 `available/` 中同名前缀的两个或一个配置链接到 `enabled/`，链接目标使用相对路径 `../available/<文件名>`。首组启动容器，其余组先执行 `nginx -t -c /run/worker-gateway/nginx.conf`，成功后执行 `nginx -s reload -c /run/worker-gateway/nginx.conf`，再逐端口确认监听和来源规则。内部管理接口拒绝，旧执行回调返回 404，关机通知只接受现行授权。
3. 从受信来源核对新连接、Bootstrap TLS 和签名发布。仓库分别验读者读取、发布者空上传后取消和越权拒绝。使用独立测试身份验证首次注册、同卡接续、旧凭据拒绝与长连接重连。生产已有 GPUStack worker 在旧无盘代理退出后重新连接，核对其就绪数和既有副本。
4. 单组回退时，撤去该组启用链接并校验、重载候选，确认该组端口释放。恢复该组旧容器的原重启策略并启动，再从原路径复验。如旧进程仍处于优雅退出阶段，确认其已结束后再启动。整批回退先停止候选，再恢复三组旧代理。回退直接使用原证书、原 ACL、原上游和已有业务状态。
