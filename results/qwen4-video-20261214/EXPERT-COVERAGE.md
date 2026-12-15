# 通过 GPUStack 复测 4080 SUPER 双路专家副本覆盖率

**将主机内存预留从 2048 降至 1024 MiB 后，启动时的专家副本覆盖率从 80.5% 升至 100%。** 专家内存自动预算增加约 0.7 GiB，实际锁页容量增加约 0.41 GiB。多出 215 个有副本的槽位，交换空间大小相同。

2026-12-15，在同一台无盘 4080 SUPER 上用同一镜像和模型文件复测。单个 GPUStack 服务每次仅启动一个实例。双路、Prefill 4096、上下文 33,792、INT8 KV、DFlash2 spec 8、动态视觉、显存预留 700 MiB，思考和 Prompt Cache 关闭。两组各加载一次，均就绪且零重启。此次只检查启动分配，没有提交视频请求。

## 两次启动的实际分配

专家槽位是显存中容纳一个专家权重的位置。引擎为输入处理和动态增长的注意力缓存规划了一段可以暂借的显存。覆盖率只统计这段中有主机内存副本的槽位比例。[引擎计数定义](https://github.com/KurrynDev13/Basalt-Ada/blob/v0.7.3-ada.2/src/core/expert_source_complement.cpp#L499-L509)

| 启动指标 | 2048 MiB | 1024 MiB |
|---|---:|---:|
| 分配前可锁页内存 GiB | 14.8 | 14.8 |
| 自动预算 GiB | 10.5 | 11.2 |
| 专家内存实际分配 / 已锁页 GiB | 10.50 / 10.50 | 10.91 / 10.91 |
| GPU 上的专家数 | 5,909 | 5,908 |
| 未放入 GPU 的专家数，按 10,240 减上行 | 4,331 | 4,332 |
| 未放入 GPU 的专家内存目标 GiB | 8.5 | 8.5 |
| 有副本 / 可借用槽位 | 890 / 1,105 | 1,105 / 1,105 |
| 覆盖率 | 80.5% | 100% |
| 无副本槽位 | 215 | 0 |
| 交换位置数 / 总容量 | 160 / 319 MiB | 160 / 319 MiB |

锁页内存是操作系统不能随意换出的主机内存，适合 GPU 访问。表中的已锁页容量包含在实际分配量内，交换位置也已计入。两次的主机内存专家份数分别为 4,331 + 890 = 5,221 和 4,332 + 1,105 = 5,437，净增 216 份，其中 215 份是显存专家副本。不同专家大小不同，两次日志没有给出逐专家清单，无法精确拆分每项的字节增量。

## 为什么预算和实际相差约 0.29 GiB

1. [规划阶段](https://github.com/KurrynDev13/Basalt-Ada/blob/v0.7.3-ada.2/src/models/qwen4exp/load/resident_plan.cpp#L243-L262)按最大专家尺寸预估可借用槽位的副本和交换空间。[自动预算](https://github.com/KurrynDev13/Basalt-Ada/blob/v0.7.3-ada.2/src/program/auto_plan.cpp#L43-L56)在预计需求和可用空间中取较小值。
2. 模型文件的专家布局包含 3 种尺寸，分别为 1.8125、1.9453125、2.1953125 MiB。按最大尺寸计算，1,105 个副本和 160 个交换位置合计约 2.71 GiB。加上约 8.5 GiB 的基础专家，得到约 11.2 GiB。
3. [实际分配](https://github.com/KurrynDev13/Basalt-Ada/blob/v0.7.3-ada.2/src/core/expert_source_complement.cpp#L75-L113)按每个槽位中专家的尺寸计费，预留交换空间后[从缓存尾部向前放置副本](https://github.com/KurrynDev13/Basalt-Ada/blob/v0.7.3-ada.2/src/core/expert_source.cpp#L132-L152)。新增 215 个副本约需 0.38～0.46 GiB，与实际总增量约 0.41 GiB 一致。全部计划槽位均有副本后，这块内存只用了 10.91 GiB。约 0.29 GiB 是取整预算与实际分配之差，不能推断为其他模块的额外占用或系统空闲量。

## 可观测范围和复测方式

GPUStack 2.2.3 的实例日志默认显示启动摘要。[Basalt-Ada](https://github.com/KurrynDev13/Basalt-Ada/blob/v0.7.3-ada.2/serve/engine/modelfile.py#L107-L115)将引擎日志写入模型缓存目录。原视频测试的双路实例已移除，日志接口返回 404，恢复后的实例使用 `previous=true` 也未取得该记录。本轮通过 [GPUStack 自定义后端入口](https://github.com/gpustack/gpustack/blob/v2.2.3/gpustack/worker/backends/custom.py#L57-L80)在模型容器内筛选启动数字，向标准输出转发，再由 GPUStack 实例日志接口获取。[生成器与复测步骤](../../tests/deploy/qwen4_video/README.md#通过-gpustack-查看-basalt-ada-启动时的专家副本)

两组均复现了[原视频测试](DUAL-RAM-1024.md)的自动预算。此次的 100% 只适用于复测启动时规划的 1,105 个槽位。[运行时](https://github.com/KurrynDev13/Basalt-Ada/blob/v0.7.3-ada.2/src/models/qwen4exp/serve/prompt_read.cpp#L325-L339)会根据正在解码的请求以及注意力缓存已经占用的槽位调整借用范围。要定位原先的重复读取，仍需在同一实例上对齐运行时借用范围、专家回填来源和 NFS 读取。仅凭这次启动计数，不能断言原视频请求期间也有 100% 覆盖率。
