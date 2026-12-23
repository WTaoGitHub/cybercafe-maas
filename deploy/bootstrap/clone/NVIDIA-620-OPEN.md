# 无盘 worker 母版升级到 NVIDIA 620 Open

**2026-12-23 · 方案已确认，尚未实装。** 在独立候选母版上保留当前内核和 580 版本锁定，先装 `nvidia-driver-620-open`。确认磁盘上的新模块完整后，再移出旧锁定文件，逐包审查并执行 `apt autoremove`。本次不执行 `apt upgrade`、`full-upgrade` 或内核升级。实际变更须另行授权。

- [驱动迁移与逐卡验收 #157](https://github.com/WTaoGitHub/cybercafe-maas/issues/157) 以 Ubuntu 24.04 x86_64、GPUStack 2.2.3 为基线。目标是同一母版适配 RTX 4070、4080、4080 SUPER、5070。每种卡单独记录结果。
- [内核维护 #158](https://github.com/WTaoGitHub/cybercafe-maas/issues/158) 单独验证无盘启动与恢复。6.14 只作过渡，不长期冻结安全更新。
- **权限边界**：操作对象限已批准的 MaaS/GPUStack 候选环境。母版不注册 worker，不运行模型。不得修改下游 KC、KeyCompute 或供应商配置。VPC 整机关停、重启、平台恢复均由管理员操作。本文不授权变更现役节点。

## 选择依据与证据边界

[620.73.04 设备表](https://download.nvidia.com/XFree86/Linux-x86_64/620.73.04/README/supportedchips.html)覆盖上述卡型。[NVIDIA 内核模块说明](https://download.nvidia.com/XFree86/Linux-x86_64/620.73.04/README/kernel_open.html)要求 Blackwell 使用 Open 模块，因此统一选择 `-open`。[CUDA 13.x](https://docs.nvidia.com/cuda/archive/13.0.2/cuda-toolkit-release-notes/index.html#cuda-driver) 要求驱动分支至少为 580。保留工具链，随驱动一起切换用户态计算库。

| 现场或试验 | 已确认 | 仍待验证 |
|---|---|---|
| RTX 5070 VPC，PCI `10de:2f04` | 535.274.02 的内核日志明确报告不支持此卡。刷新索引后推荐 620-open，安装模拟新增 17、移除 16 | 仅模拟安装。不能照搬另一台的锁定、清理清单或编译结论 |
| RTX 4080 SUPER VPC，PCI `10de:2702` | 实际运行 580.95.05 闭源模块。刷新后同样推荐 620-open。隔离模拟安装新增 17、移除 29，解除锁定后清理 6 个包，依赖检查通过 | 未实装、加载模块或用新驱动运行 CUDA 和 GPU 容器。4080 SUPER 不替代 4080 |
| 同一台 4080 SUPER 的隔离试编译 | 核对 Ubuntu 软件包摘要，按 DKMS 构建参数，用 GCC 13.3 和当前内核头文件编译 5 个模块。版本均为 620.73.04，内核标识匹配。缺少 vmlinux，跳过 BTF 调试信息生成 | 未执行安装脚本、签名、启动或真实推理 |
| RTX 4070、RTX 4080 | 厂商列为支持设备 | 本次未做这两种卡的 620 实机验收 |

**为什么保留锁定到安装完成？** [旧制镜脚本](../../../scripts/tower/install_cuda13_no_reboot.py#L37)写入了优先级 1001 的精确版本约束，见[原始安装记录](../../../results/tower-cuda-upgrade/REPORT.md#驱动阶段)。不要重跑该脚本，它会重新指定 580。锁定只提高匹配版本的优先级，显式选择 620 仍可替换旧包。

在 4080 SUPER 的包状态下，提前解锁会让 APT 尝试升级部分 580 组件，旧的 `libnvidia-cfg1-580`、`libnvidia-fbc1-580` 与 620 同类库互斥。排除 CUDA 源仍能复现冲突。保留原锁时 APT 直接移除旧组件。新驱动就位后再解锁，冲突库已移除。无需删除 CUDA 源或调整它的优先级。

连续模拟用上一步的增删包、精确版本元数据和自动安装标记重建隔离状态。单独连续运行几条 `apt -s` 不会传递状态。下文的模拟命令用于在**每次实际操作前**核对下一笔事务。

## 1. 维护窗口与回退基线

1. 管理员保留可恢复的原快照和平台恢复入口，登记候选来源、快照标识、当前启动内核、根设备、卡型与维护责任人。先确认候选与现役发布隔离。对已接入的测试节点，通过 GPUStack 停止新任务并确认在途任务结束。无法确认、仍有 GPU 占用或发现非本项目负载时暂停。
2. 在受控运维位置保留已安装包清单、APT 源和优先级、Docker 与 NVIDIA 容器配置摘要、启动及服务基线。私有备份、日志和访问凭据不得提交或带入发布快照。确认旧镜像可恢复后再写入。
3. 以下命令由管理员在候选机的 root Bash 会话中分段执行。重启前保持同一会话。每段核对通过才继续。不要批量粘贴，也不要自动确认 APT 事务。

```bash
uname -r
cat /proc/sys/kernel/random/boot_id
findmnt -no SOURCE,FSTYPE /
lspci -nnk | grep -A3 -Ei 'VGA|3D controller|Display controller'
cat /proc/version
gcc --version
mokutil --sb-state
test -f "/lib/modules/$(uname -r)/build/Makefile"
dkms status
dpkg --audit
apt-mark showhold
dpkg-query -W -f='${db:Status-Abbrev} ${Package} ${Version}\n' |
  grep -E 'nvidia|cuda-|docker|containerd|runc|dkms|linux-(image|headers)'
nvidia-smi
docker info --format '{{.ServerVersion}} {{json .Runtimes}}'
docker ps
```

核实头文件与运行内核一致，包数据库无未完成事务。4080 SUPER 应有正常的旧驱动基线。5070 上遇到已知的 535 不支持设备错误，须核对 PCI ID 和内核日志，另记为故障基线。出现设备消失、模块损坏、签名拒绝或无关错误时先排查。不得为省事关闭安全启动。

| 本次 4080 SUPER 参考基线 | 预期 |
|---|---|
| 内核及构建工具 | `6.14.0-27-generic`、匹配头文件、DKMS 3.4.4。DKMS 负责为特定内核构建和安装驱动模块 |
| CUDA | Toolkit 13.0.3、运行库 13.0.96、NVCC 13.0.88，默认路径指向 CUDA 13.0 |
| 容器 | Docker 28.2.2、containerd 1.7.28、runc 1.3.0、NVIDIA Container Toolkit 1.20.1 |
| 保持范围 | 上述包与内核均不变。若目标母版基线不同，重新核对事务和验收预期，不以本表强制升降级 |

## 2. 保留原锁，安装指定版本

在维护窗口内刷新索引。刷新失败或来源校验失败时停止，不能用过期索引替代。目标为这次验证过的 Ubuntu 包版本，源中已下架或候选变化时先重新评估及试编译。

```bash
pin=/etc/apt/preferences.d/tower-r580-5809505
version=620.73.04-0ubuntu0.24.04.1
kernel=$(uname -r)
apt -o APT::Update::Error-Mode=any update
ubuntu-drivers devices
apt-cache policy nvidia-driver-580 nvidia-driver-620-open nvidia-dkms-620-open
if test -f "$pin"; then cat "$pin"; sha256sum "$pin"; fi
apt -s install "nvidia-driver-620-open=$version"
```

- 旧锁匹配 `nvidia-*`、`libnvidia-*`、`xserver-xorg-video-nvidia-*`，版本 `580.95.05-0ubuntu1`，优先级 1001。内容不同先停查。没有该文件就跳过锁定操作，不补建旧锁。
- 对照完整包名及版本。应包含 620 Open 驱动、源码、DKMS、固件和计算库。不得移除或替换内核、无盘启动依赖、CUDA Toolkit、Docker、容器工具或业务包。数量仅作参考。涉及非预期移除、降级或依赖冲突时暂停，不用强制覆盖、批量卸载或更换软件源绕过。
- 确认实际事务与模拟一致后才接受安装。安装期间可能触发服务重载，需保持隔离。不要手动卸载正在使用的内核模块。

```bash
apt install "nvidia-driver-620-open=$version"
```

### 检查磁盘模块后才能解锁

```bash
dpkg --audit
apt-get check
dkms status -k "$kernel"
for m in nvidia nvidia_modeset nvidia_drm nvidia_uvm nvidia_peermem; do
  modinfo -k "$kernel" -F filename "$m"
  modinfo -k "$kernel" -F version "$m"
  modinfo -k "$kernel" -F vermagic "$m"
done
modinfo -k "$kernel" -F license nvidia
```

DKMS 对该内核须为 `installed`，五个模块均可读取，版本为 `620.73.04`，`vermagic` 首字段与 `uname -r` 相同，主模块许可为 `Dual MIT/GPL`。与当前已加载模块分开记录。新用户态库与仍在运行的旧模块可能暂时不匹配，此时不恢复流量，不把 `nvidia-smi` 失败当成已激活或立即重装的依据。

## 3. 解锁，再审查自动清理

仅处理已确认的旧锁。在原锁存在时，把它移到已登记的私有回退目录，目录须位于 APT 配置树及发布快照之外。由管理员提供 `ROLLBACK_DIR`，保留原权限和摘要。没有旧锁时跳过移动。不要动 CUDA 源优先级或其他规则。

```bash
if test -f "$pin"; then
  backup="${ROLLBACK_DIR:?请指定已核验的回退目录}/tower-r580-5809505"
  test ! -L "$pin" && test -d "$ROLLBACK_DIR" && test ! -e "$backup" && test ! -L "$backup" &&
    cp -a -- "$pin" "$backup" && cmp -- "$pin" "$backup" && rm -- "$pin"
fi
```

原来存在旧锁时，确认备份摘要与第 2 节一致且原路径已不存在。任一步失败就停止。检查 580、620 候选和待清理包。

```bash
apt-cache policy nvidia-driver-580 nvidia-driver-620-open
apt -s autoremove
```

4080 SUPER 参考事务只移除以下 6 个包。其他机器不要按此列表手工删除。

| 包 | 核对重点 |
|---|---|
| `libnvidia-gpucomp-580`、`nvidia-firmware-580` | 旧分支残留。确认 620 固件和计算库已安装 |
| `nvidia-firmware-535-535.274.02` | 历史 535 固件 |
| `libnvidia-egl-xcb1`、`libnvidia-egl-xlib1` | 检查有无额外图形业务依赖 |
| `nvidia-modprobe` | 旧版设备初始化辅助工具。检查有无自定义启动脚本依赖它。已核对目标 Ubuntu 包的 `71-nvidia.rules` 使用系统 `modprobe` 和包内 `ub-device-create` |

若出现计划外移除、当前或回退内核、620 组件或其他业务依赖，停止并重新审查。无待清理项可跳过。不得顺带执行全量更新或通配符清除。

```bash
apt autoremove
dpkg --audit
apt-get check
dpkg-query -W -f='${db:Status-Status} ${Package} ${Version}\n' |
  awk '$1 == "installed" && ($2 ~ /-580(-|$)/ || $3 ~ /^580[.]/)'
```

最后一条预期无输出。复查第 1 节软件版本、第 2 节磁盘模块和下一次启动的内核。模拟中已安装的 580 包为零，`autoremove` 不保证抹除旧配置、缓存或历史日志。**到此停止包操作，交管理员安排重启。**

## 4. 管理员重启后验收

记录实际启动标识及内核。先检查母版的驱动与容器，再由管理员保存候选快照并创建独立测试克隆。不得让母版本身启动 worker。

```bash
uname -r
cat /proc/sys/kernel/random/boot_id
cat /proc/driver/nvidia/version
lsmod | grep nvidia
nvidia-smi --query-gpu=name,driver_version,memory.total --format=csv
systemctl is-active docker containerd
docker info --format '{{.ServerVersion}} {{json .Runtimes}}'
readlink -f /usr/local/cuda
/usr/local/cuda/bin/nvcc --version
```

1. **宿主机**：仍为原内核。运行中为 620.73.04 Open，型号、显存与实际设备一致，无驱动库版本冲突。复查磁盘模块和内核日志。新克隆与来源快照对照同一模块文件的摘要及解压可读性，防止遗漏[同快照模块损坏 #92](https://github.com/WTaoGitHub/cybercafe-maas/issues/92)。
2. **CUDA**：将仓库的 [cuda13_probe.cu](../../../scripts/tower/cuda13_probe.cu) 放入被验收机器上登记的临时目录。进入该目录，执行 `/usr/local/cuda/bin/nvcc -arch=native cuda13_probe.cu -o cuda13_probe` 后运行 `./cuda13_probe`。须退出 0、设备数符合预期且 `kernel result=42`。不能用 `nvidia-smi` 显示的 CUDA 上限代替计算验证。
3. **Docker GPU**：确认已注册 NVIDIA 运行时。将 `CUDA_DEVEL_IMAGE` 设为已审核、本地已有且含 CUDA 13 编译器的镜像摘要引用，`PROBE_SOURCE` 设为探针源码的绝对路径，`PROBE_NAME` 设为本次独有的容器名。容器内编译运行仍须得到 42。禁止在容器中安装宿主驱动。

   ```bash
   docker run --rm --pull=never --network=none --gpus all \
     --name "${PROBE_NAME:?}" --entrypoint /bin/sh \
     --mount "type=bind,src=${PROBE_SOURCE:?},dst=/probe.cu,readonly" \
     "${CUDA_DEVEL_IMAGE:?}" -ec 'nvcc -arch=native /probe.cu -o /tmp/probe && /tmp/probe'
   ```

4. **克隆与业务**：清理母版探针与测试容器，确认回退备份在镜像外、母版无实例身份后再封版。每种卡的独立克隆都要重复前三项，并按[无盘发布清理](../../../docs/framework/DYNAMIC-CONCURRENCY-IMPLEMENTATION.md#无盘-worker-发布清理)和[运维手册](../../../docs/handbooks/OPERATIONS.md)检查。核对新启动、身份、GPU UUID、对应集群注册路径、GPUStack Ready 及新心跳。通过 GPUStack 自动选卡，使用能装入该卡的已审核模型，确认实际服务副本位于目标克隆。通过 MaaS 经 GPUStack 的逻辑入口验证固定样本、结果和一次成功计量，再重建测试副本复测。不得直连 worker 或引擎、固定设备或绕过认证。无法确认命中目标克隆时记为未验证。
5. **发布**：每种卡分别记录快照、内核、驱动、宿主和容器计算结果、实际推理镜像、注册与计量、回退验证及责任人。只放行通过的组合，先小范围观察再扩展。验收失败或缺证据时保留原发布。

## 5. 停止条件与回退

- **写包前**：计划不符直接终止，基线保持不动。若已开始写包，保留脱敏的事务差异、DKMS 构建错误和运行状态，停止后续清理及推广。
- **解锁后**：仅需恢复原 APT 策略时，核对备份摘要、文件权限与目标路径后由管理员恢复原文件。恢复锁定不会恢复驱动。驱动、根盘、容器或业务任一验收失败时，隔离候选并由管理员恢复已验证的原快照或切回原发布，复验原卡型的内核、驱动、容器和推理。旧 535 快照不能作为 5070 可用性证明，未通过的卡型保持停用。
- **回退与清理**：不在活跃节点混装两个驱动分支。恢复前不要删除回退材料。回退材料留在受控位置，避免写入发布镜像。验证临时文件、容器和测试数据已清理，记录仍未通过的项目。

## 6. 后续内核维护

[Ubuntu HWE](https://ubuntu.com/kernel/lifecycle) 为长期支持版滚动提供新内核。此前全量升级模拟会引入 `7.0.0-56-generic`，同时更新 DKMS 和容器工具。根设备为 `/dev/swblock_sysroot`，尚未确认供应商是否依赖特定内核模块。按 [#158](https://github.com/WTaoGitHub/cybercafe-maas/issues/158) 在独立克隆核实供应商支持、早期启动镜像、根盘和网络恢复，再验证新内核模块、CUDA、Docker、逐卡推理和旧快照回退。届时按维护周期重新选取受支持版本，不直接沿用历史包号。
