# P3 私有统一入口与网络旁路边界（历史记录）

[旧双机部署工具已退役 #52](https://github.com/WTaoGitHub/cybercafe-maas/issues/52)。当前部署分别参考[同机容器私网入口](../../deploy/maas/CONTAINER-HTTP.md)、[worker 网关](../../deploy/maas/control-plane/stacks/worker-gateway/README.md)和[无盘克隆网络保护](../../deploy/bootstrap/clone/network/README.md)。

## 2026-10-20 双机试点

001 的私有 Nginx 监听回环端口 18831。旧规则在 001 和 002 上拦截对受保护端口的未授权访问，覆盖宿主机、Docker 端口映射和容器地址。两台主机之间的例外依赖固定地址与网卡。原来的 H3 回环代理不经过入口，后来随隧道一同[停用](../../results/h3-parked/README.md)。

当时在隔离网络中检查了 IPv4、IPv6 和 Docker 转发，并经 Nginx 验证同步 OCR、异步任务、维护暂停与恢复。直接访问容器地址在应用规则前就已受阻。详见[网络验收报告](../../results/maas-p3-boundary/REPORT.html)、[维护记录](P3-MAINTENANCE.md)和[节点维护记录](P3-NODE-MAINTENANCE.md)。

## 旧主机处置

仓库退役不触发主机卸载。旧安装器曾为 Docker 添加对防火墙启动服务的强依赖。若发现旧安装，先核对实际角色、Docker 启动依赖、定时器、网络保护和回退材料。直接删除主机脚本可能让 Docker 下次启动失败。主机名可能被新的 worker 复用，不能凭名称认定机器仍属旧双机部署。
