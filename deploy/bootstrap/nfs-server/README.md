# 新PC只读NFS服务交接

服务端真实文件目录为用户指定的`/root/maas/data/modelsWeights`。本配置将该专用目录作为NFSv4根（`fsid=0`），因此客户端source为`<已核验的新PC地址>:/`；这个远端根只包含模型共享目录，不导出服务器系统根。宿主路径继续为`/srv/maas/models`。不得把旧示例中的完整服务器磁盘路径直接拼在NFSv4根之后。

新 PC 的模型 NFS 和 [worker 入口网关](../../maas/control-plane/stacks/worker-gateway/README.md) 只允许 `10.222.0.0/21` 和 `10.11.31.0/24`。以服务端看到的源地址为准。GPUStack 注册不会自动放行其他网段。部署前将监听地址示例替换为核验的新 PC 私网地址，真实连接和渲染配置留在私有操作目录。

服务端安装`nfs-kernel-server`，仅启用NFSv4/TCP。将`maas-models.conf.example`渲染到`/etc/nfs.conf.d/maas-models.conf`，只绑定核验的私网IPv4；将exports渲染到`/etc/exports.d/maas-models.exports`。权限为root:root/0644，原配置先备份。NFSv4不需要给客户端开放rpcbind或动态mountd端口；若rpcbind此前没有业务，可保持其socket/service禁用以避免新引入监听。

NFS 启动前，systemd 配置将 IPv4 TCP 2049 流量引入 `MAAS-MODEL-NFS` 链。两个授权网段通过 `RETURN` 继续接受原 INPUT 策略检查，链末尾拒绝其他来源。IPv6 TCP 2049 仍拒绝，UDP 2049 仍丢弃。规则安装失败时 NFS 不启动。

变更时先备份导出和防火墙配置，核对存量客户端。同步更新 exports 和 systemd 启动规则，执行 `systemctl daemon-reload` 和 `exportfs -ra`。启动规则只补缺项，不能自动删除旧授权。核对专用链后，精确替换旧网段规则，保留末尾拒绝和原 INPUT 策略。核对 `exportfs -v` 和 `iptables -S MAAS-MODEL-NFS`，确认两处只含批准的网段，再验证客户端读取和网段外拒绝。

导出使用`ro,sync,root_squash,all_squash`，不放开共享写权限或映射客户端root。该目录是ext4中的子目录，使用`subtree_check`约束文件句柄访问范围；已发布目录不移动或改名，减少子树检查的旧句柄风险。模型目录只放已发布文件；以实际读取UID验证目录遍历和普通文件读取，不对`/root`或既有模型做递归chmod。首次试点只放固定小测试文件，不下载/迁移模型权重。

## 镜像内置权重的占位目录

发布或恢复共享目录时，在服务端提供 `image-contained/model/deployment.json`，内容使用 [Bootstrap 的 MARKER 定义](../../../maas_bootstrap/storage.py)。目录使用 0755，文件使用 0644。先在共享目录外的同一文件系统写好文件，再原子发布。已有文件先核对内容，发现冲突时保留原文件并排查。

标准 NFS worker 的 GPUStack 容器通过 `/srv/maas/models/image-contained/model` 读取占位目录。启动命令直接使用镜像内文件的模型可以共用这个路径。若部署需引用独立配置目录，应为它提供自己的路径，并检查所有可能调度到的 worker 都能读取。恢复共享目录后，先确认容器能读取只读 NFS 上的标记，再启动一个实例并用真实图片验证。 [PP-OCRv4 实测](../../../results/maas-nfs-image-marker-20261119/REPORT.md)

## 验证和运行边界

先验证客户端按需入口不触发远端，再显式读取并核对摘要。服务端拒写使用独立试验子目录，令该子目录在本地对匿名用户可写，客户端另做短暂的`rw`试验挂载；只有此时服务端仍返回EROFS，才能将拒写归因于服务端export。该挂载不运行模型，试验结束正常卸载并检查无遗留进程。错误来源、错误摘要和不可达只影响独立试验单元，不能停止共享NFS或重启001/002来制造故障。

安装前后核对VM/主机启动标识、Docker和既有容器启动时间；仅以容器不变、实际服务健康及试点证据证明对应范围。母版、平台快照及真实新VPC首启另行交付，不能用本次挂载替代。
