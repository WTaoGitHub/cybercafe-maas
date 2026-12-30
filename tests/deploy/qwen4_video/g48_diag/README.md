# G48-A 专家借用诊断

只适用于单卡 RTX 5070、Basalt v0.11.0-cu130 的 Qwen4-35B-A3B-NVFP4 和[近 48K 双路负载](../soak_d2.py)。通过 GPUStack 的临时后端运行，保持正式 G 的配置不变。不要将观察器设为系统或生产环境的预加载库。

## 前置检查与构建

- 在 Linux x86-64、glibc 上使用 GCC 和 CUDA 13.0 头文件，包括 CRT、运行时和 CUPTI。CUPTI 是 NVIDIA 提供的 CUDA 调用观测接口。复测用 CUPTI 13.0.85、运行时 13.0.96、CRT 13.0.88。
- 先用 [expert_reads.py](../expert_reads.py) 和权重布局核对模型文件。当前只识别 34,384,266,513 字节的包，专家区从 155,189,248 字节开始，40 层，每层 256 个专家，每个占 1,769,488 字节。其他模型须重新核对。单次上传的驻留表是 10,240 个 int32，保存每个专家所在的显存位置，−1 表示不在显存。
- 编译并将观察器、匹配版本的 `libcupti.so.13` 和 `relay.py` 放入测试副本专用目录。只通过 GPUStack 临时后端的入口在容器内复制并校验文件。不得改动原始镜像、权重或 worker 系统配置。

```sh
gcc -std=gnu11 -Wall -Werror -O2 -fPIC -shared -I"$CUDA_HOME/include" observer.c -ldl -pthread -o observe.so
```

## 采集

入口将 `G48_DIR` 导出为容器内本次测试新建的私有目录绝对路径。放好文件后，在原有入口命令之前执行以下逻辑，保留 GPUStack 传入的参数。

```sh
python3 -u -B "$G48_DIR/relay.py" &
export LD_PRELOAD="$G48_DIR/observe.so"
exec /opt/basalt/launch "$@"
```

1. 从启动起持续通过 GPUStack 实例日志接口收集 `D48` 行，按第二列递增序号去重，绝不能跨过缺号。进度行可能穿插在同一行中，遇到缺号回查原文。每次使用全新目录。若实例重启，分开记录。中继每 50 ms 轮询原生引擎日志及观察器输出，探测到内存预算已定才通知观察器加载 CUPTI，避免提前占用预算。必须复核 `INIT` 末两项均为 0、启动覆盖率完整、且出现 `T`。
2. 用 GPUStack 的鉴权逻辑路由跑 46,004 token 输入。每阶段单独启动[服务端 NFS 探针](../expert_reads.bt)，按模型文件设备、inode 和本轮 worker 来源地址同时过滤。另一探针对相同条件独立累加 `arg3`，输出 `@target: 字节数`。保留每次完成的单调时钟纳秒、偏移、长度。负载客户端和 NFS 探针必须在同一主机，worker 墙钟偏差需小于 100 ms。
3. 将连续的诊断行保存为 `diag`。在 `soak_d2.py` 输出目录 `soak/` 的同级放置 `soak.read` 和 `soak.sum`。用 Python 3.10+ 运行 `python3 join.py soak diag result`。使用新前缀，避免覆盖。每次测试后删除临时副本、密钥、挂载区中的测试文件及原始日志。

## 复核

- 第三列是中继读到该行的微秒时间。原生日志 `L` 给出每次 KV 分配的前后位置数。观察器 `T` 记录表上传时刻、表序号、变化前后最大位置加一、驻留数量、移除和新增数、被移除的最小和最大位置。表序号包含未输出的普通交换。解析器要求长输入的借用和归还互为逆操作，且借出连续尾部。本测试每次输入处理超过 700 个位置，视觉暂借只有 604 个。
- `R` 记录 pread 或 pread64 的起止微秒、表序号、当前最大位置加一、专家编号、当前位置、上一次驻留位置和返回字节数。只有命中上述文件大小、偏移和长度的完整专家读取才纳入。依据[文件回退条件](https://github.com/jesdga95/basalt/blob/v0.11.0/src/core/expert_source.cpp#L564-L574)识别缺副本的专家。观察器不读取内存副本指针，也不覆盖其他文件访问方式。
- 输出 `*-kv.csv`、`*-loans.csv`、`*-experts.csv` 和 `*-nfs.csv`，空表略过。时间均为相对阶段起点的微秒。用 `prefill` 连接四表，借用次序从 1 开始，`client_index` 从 0 开始。请求按首段正文时间配对，不能仅凭双路提交次序推断。NFS 事件按借用时间前后各放宽 100 ms 配对，再核对偏移。`start_id` 对应起始页，`overlaps` 是单笔覆盖的专家，`range_experts` 是同次借用内连续文件范围覆盖的缺副本专家。检查区间是否均有匹配，并核对未越界的对照。脚本不会预设越界必然读文件。
- 只归档脱敏数据。版本、输入长度、文件格式或运行方式变化后须重新验证这些假设，尤其是日志格式、借用规模、表结构和时间窗口。

## 固定 KV 和部分备份的对照

[compare.py](compare.py) 用于 G48-B、C、D 的多阶段对照。每组单独使用一个目录，保留 `join.py` 所需的连续 `diag` 及各阶段的 `.read` 和 `.sum`，另外保存以下文件，均不得包含请求体、凭据或模型回答。

- 同一客户端兼 NFS 服务端在测试前用 Python 的 `print(time.time_ns(), time.monotonic_ns())` 保存一行到 `clock`。运行期间不能重启或跳变墙钟。
- 每个阶段的 `阶段名.start` 和 `阶段名.end` 各写入一个 `time.time()` 秒值。两者包住整个回放，且在两个探针均就绪之后开始、任一探针退出之前结束。
- 除 `edge` 双路文本边界以外，每个阶段目录提供 `metrics.jsonl`，使用 [原批](../measure_concurrent.py)或[长窗口](../soak_d2.py)的字段。只纳入每个请求恰好一次大块借用、输入 token 计数比引擎处理数多 1 的测试。边界阶段仅匹配有借用日志的长请求。

```sh
python3 compare.py "$B" result-b edge warm batch nearwarm short soak
python3 compare.py "$C" result-c edge warm batch nearwarm short soak
python3 compare.py --elastic-kv "$D" result-d edge warm batch nearwarm short soak
```

相同的单卡模型中，`--vram-elastic` 使会话 KV 在启动时完整分配，B、C 用默认分析模式。D 延续 A 的弹性 KV，启用 `--elastic-kv` 分析选项。D 的额外 KV 表中，输入分配按原生日志相差小于 200 ms、容量在输入长度至输入长度加 512 之间匹配，必须唯一。生成阶段的 `prefill` 留空。当前用例的输入借用均超过 700 个专家位置，视觉借用小于该值。脚本核对每次借用和紧随的归还，并检验客户端数量和输入长度。

`planned_boundary` 是启动位置总数减去计划备份数，`backed_boundary` 减去实际备份数。`outside_plan` 和 `outside_ram` 分别统计低于这两条边界的位置数。要另外核对 `last_slot` 的逐次集合，确认是否恰好对应缺副本的专家。两个相邻输入在时间容差内可能同时出现，故仅用实测有专家文件调用的驻留表做网络事件候选，要求每笔事件时间唯一匹配、连续文件区间有偏移交集，且与独立字节计数相符。没有文件调用却出现网络读、日志缺号或匹配不唯一时，停止并检查原始记录。各阶段相对时间和序号单独计，跨表使用组别、阶段名和表序号关联。

### 单路 S1 的分批归还

S1 的 `--kv-pool full` 在本次启动时先建立基础映射，再预留完整容量。请求期仍有 KV 映射日志。另一个变化是单路图像请求在输入处理后可以分批把专家移回显存，第一次上传的驻留表可能只恢复一部分。保留借出时的完整尾部检查，用第一次恢复作为核对专家文件读取的终点。

```sh
python3 -B compare.py --elastic-kv --staged-return "$RUN" result-s1 warm batch calibrate mixed
```

仅在确认存在分批归还时启用 `--staged-return`。要求紧随借出的下一次上传从借出后的数量开始、只有新增、数量增长与新增数相等，且不超过借出前的容量。输出 `first_restore_us` 和 `first_restored` 表示首次恢复时间和这次恢复的数量，`first_minus_restore_us` 是客户端首段正文时间减去首次恢复时间。这些列不能用来推算全部恢复完成的时间。仍需核对下一次借用前的实际容量、所有完整专家读取的表号及两个独立的 NFS 计数。默认模式继续要求一次归还全部借用位置。
