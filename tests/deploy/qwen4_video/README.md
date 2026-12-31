# 用 GPUStack 复测 Qwen4 视频标注

[公网与局域网 Chat 压测运行说明](LAN-12H.md)支持配置入口、模型名、并发和发压时长，运行后自动生成离线 HTML 报告。公网使用 `--base-url https://gateway.example.com/v1`，MaaS 根地址仍自动补齐 `/maas/v1`。默认仅做离线检查。

下文介绍 GPUStack 接口的单路和并发复测。运行会占用已部署的模型实例并产生推理计量。先确认测试时段和访问权限，使用独立的临时目录。脚本不会改模型配置。

## 双路上下文边界

在 GPUStack 上用独立鉴权路由部署 Basalt-Ada Qwen4，关闭思考，设置两路并发。用 Python 3.10+ 标准库运行 [probe_context.py](probe_context.py)。设置 `GPUSTACK_URL` 为 GPUStack 根地址（HTTPS 或本机回环，不含 /v1），`GPUSTACK_KEY_FILE` 指向仅授权该路由的推理密钥文件，`MODEL` 为逻辑路由名。最后一个参数为每路实际配置的上下文长度，可选 33792、40960、49152。

```sh
python3 -B tests/deploy/qwen4_video/probe_context.py "$MODEL" 40960
```

脚本共发送 4 次 Chat 请求。先用短文本测量模板开销，再并发提交两条重复文本，分别用满窗口和少用一个位置。两条均申请 16 个输出 token，另给引擎预留 8 个位置，检查实际输入计数、自然停止和回答 OK。最后对较长输入申请 17 个输出 token，检查 HTTP 400 和上下文超限原因。该测试只验证请求边界，不能证明长文本理解能力或长输出稳定性。实际并行情况需另查 GPUStack 实例日志。

## D2 双路近 48K 多图长稳

在有权读取 NFS 服务端计数的 Linux 控制面运行，使用 Python 3.10+、Pillow（本轮为 10.2.0）、requests、jsonschema。先按[连续测试 150 个不同窗口](#连续测试-150-个不同窗口)取得原始请求目录 `INPUT`，在权限受限的独立目录 `RUN` 中准备数据。输入包含真实视频帧，使用后清理。用 GPUStack 独立鉴权路由 `MODEL`，设 `GPUSTACK_URL` 为 GPUStack 根地址（HTTPS 或本机回环，不带 /v1），`GPUSTACK_KEY_FILE` 指向仅授权此路由的密钥文件。脚本不改部署。

```sh
cd tests/deploy/qwen4_video
python3 -B prepare_d2.py "$INPUT" "$RUN/near"
python3 -B soak_d2.py "$RUN/near" "$MODEL" "$RUN/warm"
# 检查预热的 metrics.jsonl 和 GPUStack 实例日志，再开始计时。
# 筛选时各组在预热后各跑一遍相同的前 10 窗，长稳时单独预热后直接计时。
python3 -B soak_d2.py "$RUN/near" "$MODEL" "$RUN/short" --count 10
python3 -B soak_d2.py "$RUN/near" "$MODEL" "$RUN/soak" --seconds 3600
```

[prepare_d2.py](prepare_d2.py) 校验原始摘要，选 68 个完整 60 图窗口。每帧按比例放大、居中补黑边到 1024 × 736，重新编码为 JPEG，申请输出 3,072。逐窗检查 JPEG 总量及请求体大小。D2 预期为 46,004 输入 token，其中图片 44,160。实际计数依赖引擎、模板和模型版本，换部署时先复核。

[soak_d2.py](soak_d2.py) 预热发送 009、040、044。正数时长按原编号顺序循环，两个客户端各自收到完整响应后立即取下一窗，不重试。计时到期后等在途请求结束。创建输出目录下的 `STOP` 文件，或连续三次出现协议失败，都会提前停止派发。输出达到上限、标注顺序或其他结构检查失败单独记录。结束后核对 `end.json` 的 `stopped` 和 `issued`，逐条检查 `metrics.jsonl` 的终态、token 计数和标注字段。`worker` 为客户端编号，`gap_s` 为相邻两次非空正文增量之间的最大间隔。脚本不保存回答原文。

`--count N` 与 `--seconds` 互斥。固定窗数模式从清单开头按顺序派发 1 至 68 个不同窗口，两路共享总数，不另发预热。核对 `end.json` 的 `issued` 等于 `count` 且 `stopped` 为假。以整批完成数除以 `end_mono - start_mono` 计算吞吐，同时比较输出长度、首段等待和标注通过数。

`start.json` 和 `end.json` 中的读取计数为全站累计值。要区分本模型与其他任务，加载前另启[按客户端和权重文件过滤的探针](#区分不同-worker-的模型读取并记录服务端耗时)，按两个文件中的单调时钟秒数截取读取完成事件。另通过 GPUStack 采样主机和 GPU 内存、实例 ID 和重启计数，并在结束后用实例日志核对输入、输出和完成记录。

## 制作公网与局域网通用压测包

从仓库根目录运行。需要 Python 3.10+。KIT 指向[首轮压测](../../../results/qwen4-lan-20261216/README.md)的私有原包，包含 Chat 请求目录 input、manifest.json、wh.md、vox.md 和 LICENSE。ZIP 指向 Git 跟踪范围外的新文件。打包器核对原始 15 窗请求摘要，按白名单写入测试包。原始数据、压测结果和凭据均需私下保管。

```sh
python3 -B tests/deploy/qwen4_video/package_soak.py "$KIT" "$ZIP"
python3 -B -m zipfile -t "$ZIP"
python3 -B -m pytest -q tests/deploy/qwen4_video/test_soak_chat.py
```

客户端只依赖标准库，开发回归测试需要 pytest。解压后按包内 README.md 自检和运行。与[首轮故障记录](../../../results/qwen4-lan-20261216/README.md)对照时注意，当前压测只统计协议成功，原先的标注检查仍用于下方独立的 Responses 评测。

如需验收同实例长稳，在 GPUStack 记录实例、重启次数和卡号，每分钟采样实例状态、worker 内存与显存，按正式发起时间对齐每小时数据。单独说明缺样、重启和实例替换。运行前登记测试目录、进程及凭据归属。运行后按服务端请求 ID、准入记录和[用量列表](../../../docs/api/README.md#用量列表分页与对账)核对预热和正式请求，按项目约定清理可确认归属本轮的资源。

## 比较 Basalt 启动时的内存和显存

仅用于 GPUStack 的独立测试副本，不提交推理。需要 Linux 容器内的 Python 3、NVML、可读的进程状态、cgroup v2 统计、默认的 `~/.cache/basalt/*/engine.log` 和原镜像的 `/opt/basalt/launch`。cgroup 是 Linux 为一组进程统计和限制资源的机制。使用单卡容器，确保可见设备 0 是实际分配的 GPU。

1. 执行 `python3 -B tests/deploy/qwen4_video/startup_memory_entrypoint.py --entrypoint`，把完整输出作为临时后端各版本的 `entrypoint`。沿用相同的命令模板、健康检查和[双路参数](../../../deploy/gpustack-models/models/qwen4-35b-a3b-nvfp4-5070.yaml)。两个版本分别引用各自的镜像摘要。保留自动选卡、独立鉴权路径和单副本，关闭出错重启。
2. 从 GPUStack 记录启动前的 worker 内存和显存。启动后核对实际 worker、镜像、参数和只读挂载。就绪后等约 12 秒，从 `GET /v2/model-instances/{id}/logs?follow=false&tail=5000` 提取采样。先将副本缩为零，核对实例退出和显存释放，再切换版本。调度到不同机器时不能作为同机对照。结束后删除临时部署、路由和后端。
3. 只提取行首为 `BMS ` 的数字行。第一列是相对探针启动的毫秒数，后续依次为 `MemTotal MemAvailable MemFree Cached Shmem AnonPages SUnreclaim PageTables Mlocked Unevictable`、NVML 整卡已用显存、同用户进程（不含采样器）的 `RssAnon RssFile RssShmem VmLck VmPin Threads` 之和、容器 `anon file shmem kernel pagetables slab_unreclaimable`。除线程数外均为 KiB，缺失的系统或容器字段记为 -1。进程、容器、主机是重叠口径。整机已用内存按 `MemTotal - MemAvailable` 计算。
4. 前 65 秒约每 0.2 秒采样，之后约每 0.6 秒。用 `BME` 的毫秒数对齐启动日志，按 `RAM floor`、`expert cache auto` 和 `lendable slots` 等事件核对引擎瞬时读数。日志观察时间可能晚于实际分配。NVML 初始化可能改变首次显存读数。入口到 20 分钟会终止测试服务，测试后不能用它长期接单。仅归档脱敏后的数字和对照结果。

## 通过 GPUStack 查看 Basalt-Ada 启动时的专家副本

适用 GPUStack 2.2.3 和 [Basalt-Ada v0.7.3-ada.2 自定义后端](../../../deploy/gpustack-models/backends/basalt-ada-custom.yaml)。模型容器内需有 `/bin/sh`、`awk`、`sleep`，且引擎日志位于当前用户的 `.cache/basalt` 目录。此方法需要重新加载模型，适合已安排的测试时段。无需提交推理请求。

1. 在 GPUStack 当前实例日志的 `[server] engine log` 行找到 `engine.log` 的上级目录名，将这 16 位小写十六进制字符作为 `CACHE_ID`。模型包变化后重新核对。生成器只向标准输出写一条容器启动命令。

   ```sh
   python3 -B tests/deploy/qwen4_video/coverage_entrypoint.py "$CACHE_ID"
   ```

2. 通过 GPUStack 复制一份临时自定义后端，保留版本、镜像摘要、健康检查、环境和 `run_command`。仅将对应版本的 `entrypoint` 设置为生成器的完整输出，使用原始字符串，保留内嵌换行和引号。不要覆盖共享后端。入口以原参数执行 `basalt serve`，并在容器内短暂监听本次启动新增的日志行。只有指定分配项的数字会转发到标准输出。
3. 备份模型配置并确认空闲，通过 GPUStack 将原模型缩至零副本，等实例退出，再使用临时后端启动一个副本，核对 worker、并发、分块和内存预留。读取 `GET /v2/model-instances/{id}/logs?follow=false&tail=5000`。等实例就绪并出现单独一行 `Q4MEM complete`，只取以 `Q4MEM ` 开头的行，排除启动命令回显。若出现 `missing_tools`、`timeout` 或缺字段，按缺测处理。实例删除前保存汇总，历史实例日志可能无法再取回。
4. `backed_lendable X Y` 表示可借用的 Y 个显存槽位中，X 个在主机内存中也保存了专家权重。Y 大于零时覆盖率为 X/Y。`resident_pinned_GiB` 的两个数字分别为实际驻留和其中已锁页的容量，不能相加。`spares_count_sizes_MiB` 依次给出交换位置数、大小种类数和总 MiB，这部分已包含在驻留容量内。`resident_GiB_gpu_count` 最后一列是显存中的专家数。启动覆盖率和请求期间的专家缓存命中率分开统计。
5. 每组独立启动，同一时刻只留一个副本。结束后通过 GPUStack 恢复原后端、参数及副本数，核验就绪和模型路由，再删除本轮临时后端。不要把模型私有日志或控制面配置加入仓库。

### 同步采集 KV、Prefill 和 NFS 事件

需要在同一实例运行请求时，用下列命令替换上节的生成器。版本、模型容器和恢复步骤相同，另需容器提供 `wc` 和支持 `+%s` 的 `date`。生成器输出不含凭据。只在临时诊断后端使用。

```sh
python3 -B tests/deploy/qwen4_video/dynamic_entrypoint.py "$CACHE_ID"
```

- 容器每秒检查一次本次引擎启动后追加的完整行，最多 1,500 次。适合短测，期间日志不能轮转。按 GPUStack 实例 ID 持续取日志，保留行首为 `Q4DYN` 的数字事件和 `Q4CLOCK` 时钟样本。不要匹配启动命令回显。按日志行号和事件类型去重。此模式会持续采样，等待 `backed_lendable` 和实例就绪即可开始，不产生 `Q4MEM complete`。
- `Q4DYN` 后依次为引擎日志行号、容器时分秒（缺失为 `--`）、事件名和数值。`kv_plan` 给出每会话初始 cells、尚未分配的 GiB 和规划槽位数。`kv_grow` 给出扩容后的 cells、实际追加的 MiB、扩容前后专家槽位数和毫秒数。`kv_trim` 给出释放前后 cells、前后专家槽位数和毫秒数。用每次所报前后值，期间缓存可能重新增长。
- `loan_tokens_chunk_need_free_floor` 给出待处理 token 数、分块大小、工作区所需 GiB、当前空闲 GiB 及独立分配后要求保留的 GiB。该行不含实际借用槽位数。`prompt_slots_GiB` 是启动规划。不要把缺少某个事件解释为计数为零。
- 复用下方并发客户端，在同实例按预热串行、预热双路、正式双路的顺序执行。通过 GPUStack 对齐 `sN read`、`live`、`sN done` 和 HTTP 返回 token 数。用 `Q4CLOCK` 检查容器时间与采集端时间偏差，注明秒级时间精度。在已授权的 NFS 服务端按模型文件的设备与 inode 过滤 `nfsd_read_done`，只保留时间、偏移和长度。先用采集端的单调时钟和墙钟对齐，再截取正式批，按模型文件的 `experts.layout` 统计区间并集。服务端读量包括文件预读，无法据此识别每个调用栈。

## 准备

- Python 3.10+、requests、FFmpeg 7.1。输入为项目 2026-12-10 的 H3 视频集 `h3-community-20261210-dacf/videos` 下的 25 个 MP4，视频未随代码分发。换素材时按各段可用帧数调整 `prepare.py` 中的文件名规则和裁剪。
- 在 GPUStack 确认只有一个目标实例、没有旁路流量。使用 Qwen4-35B-A3B UD-Q4_K_XL、BF16 视觉投影、Basalt-Ada v0.7.3-ada.2。复测时的参数见下方。测试前保存原参数，测试后通过 GPUStack 恢复并验证。
- 设置 `GPUSTACK_URL` 为 GPUStack 根地址（HTTPS 或本机回环，不带 /v1），`GPUSTACK_KEY_FILE` 指向有权使用该路由的现有密钥文件。不要把密钥、视频、回答或日志提交到 Git。

```text
--max-context 33792 --max-running 1 --kv int8 --drafter dflash2 --spec 8
--vision dynamic --reasoning-effort none --ple-io ram --ram-reserve-mib 3072
--vram-reserve-mib 700 --allowed-host api.openai.com --prompt-cache 0
```

## 运行

设 `VIDEOS` 为上述源目录，`WORK` 为已登记的本次测试目录。从仓库根目录执行。

```sh
python3 -B tests/deploy/qwen4_video/prepare.py "$VIDEOS" "$WORK/frames"
python3 -B tests/deploy/qwen4_video/bench.py "$WORK/frames" "$WORK/batch.jsonl"
python3 -B tests/deploy/qwen4_video/summarize.py "$WORK/batch.jsonl" "$WORK/events.txt" "$WORK/metrics.csv"
```

1. 以每秒 24 帧输出 864×480 JPEG，连续分组，在组之间按固定种子打乱。共 130 组 50 张和 20 组 49 张。预热可用独立目录的其他图像执行 `--count 1`，不要将预热计入正式样本。图像特征缓存独立于 Prompt Cache，复测同一批图像时需说明是否可能复用。
2. 在控制平面运行客户端。测量从发出 HTTP 请求到第一个非空正文和流结束的时间，排除客户端组装请求体的时间。逐条落盘，仅记录指标。温度 0，最多 1,200 输出 tokens。先用 `--count N` 可跑短测。正式计时期间避免插入其他请求。
3. 使用 GPUStack 实例日志接口获取同一批次的 `[server] images=`、`[server] s1 read`、`[server] s1 done` 行，按原顺序保存至 `events.txt`。排除预热和其他请求。每条按图片数、输入和输出 token 数、Prefill 耗时交叉校验。缺失字段、出现提示词复用或思考时中止汇总。
4. Prefill 和 Decode 分别以处理的总 token 数除以对应引擎总秒数。首字延迟从客户端首个非空正文和引擎 ttft 两处分别统计。P95 取升序第 ⌈0.95N⌉ 项。CSV 中 observed_last_position_s 表示第一次看到输入进度为总数减一时的已用整秒数，留空表示没采到。它只能估计该进度之后的时间，不能直接当作读盘计时。segments 为 -1 表示 JSON 或字段类型无法解析。统计不评定标注语义质量。

## 可选的共享存储对照

仅在有权限读 Linux NFS 服务端计数、且可从该机访问 GPUStack 逻辑入口时运行。需要该机能读到已抽好的图像。脚本使用第 24 组图，先测试短文本、长文本，再测试 50 帧，输出上限均为 64。为避免复用视觉特征，指定一组未测过的图像，例如 `--index 23`。每条请求前测 4 秒空闲基线。标准输出为逐条指标，采样文件两列分别为相对秒数和 NFS 累计读取字节数。计数包含其他客户端，不能直接当作一个进程的读量。

```sh
python3 -B tests/deploy/qwen4_video/probe_nfs.py "$WORK/frames" "$WORK/nfs.csv" --index 23
```

## 验证三款 Qwen 的原生 Responses 与用量

[`probe_responses.py`](probe_responses.py) 用于 [#136](https://github.com/WTaoGitHub/cybercafe-maas/issues/136) 的 GPUStack 原生预检。它会串行提交真实推理并产生上游用量。确认测试时段后，使用 Python 3.10+、requests、Pillow 和支持 Draft 2020-12 的 jsonschema。按上文设置 `GPUSTACK_URL` 和 `GPUSTACK_KEY_FILE`，凭据须能访问待测路由。无需修改部署或读取实例日志。

```sh
# 三款模型的短请求共 38 次。仅测一个模型时传 --model 和完整路由名。
python3 -B tests/deploy/qwen4_video/probe_responses.py
# 完整矩阵共 42 次，包含短请求。使用下一节准备的私有 60 图模板，二选一运行。
python3 -B tests/deploy/qwen4_video/probe_responses.py --window "$WORK/input/0.json"
```

两种返回模式均校验模型名、正文或截断原因、输入输出用量、总量和明细。9B 单独验证 `reasoning.effort=none`，其他短请求用 `chat_template_kwargs.enable_thinking=false`。两款 Qwen4 额外检查两张图片的顺序、普通 JSON Schema 和与提示词冲突的严格枚举。流式还检查创建事件、唯一终态和正文拼接。脚本针对当前 GPUStack 每条事件单行 `data:` 的格式，输出逐请求 JSON 指标，不保存正文或图片。存在失败时以非零状态退出，网络异常立即停止且不重试。保留 60BASE 许可与署名，测试后清理临时素材和请求。

## Q4_K_XL 原生图片计数对照

[`probe_counts.py`](probe_counts.py) 是独立的串行测试，走 GPUStack 逻辑入口 `/v1/responses`，只调用 `qwen4-35b-a3b-ud-q4-k-xl`。需要 Python 3.10+、requests、Pillow、DejaVu Sans 和 FFmpeg 7.1。使用上文的 GPUStack 环境变量和已授权的推理凭据，确认该模型有就绪实例。每次运行会产生真实上游用量，不改部署，不重试。

按下一节的 60BASE 许可及固定版本准备 `folding-clothes.mp4`，对照 `videos/metadata.jsonl` 核验 SHA-256，保留署名与许可。将 `WORK` 设为新建的私有工作目录，`SOURCE` 指向样本所在目录。按需执行各组，全部四组共 310 次推理。输出名必须唯一，文件名用作请求 ID 前缀。

```sh
umask 077
mkdir "$WORK/frames"
ffmpeg -nostdin -v error -ss 2.5 -i "$SOURCE/folding-clothes.mp4" -an \
  -vf 'fps=4,scale=768:432,pad=768:504:0:36,setsar=1' -frames:v 60 -q:v 3 "$WORK/frames/%03d.jpg"
for suite in base controls format schema; do
  python3 -B tests/deploy/qwen4_video/probe_counts.py "$WORK/frames" \
    "$WORK/$RUN_ID-$suite.jsonl" --suite "$suite" || break
done
```

运行前设置本次专用的 `RUN_ID`。字体不在默认位置时传 `--font`。四组依次测试帧间距与重复请求、文字提示与固定种子、可见标签与自由文本、Schema 与 JSON 提示交叉对照。每组打乱顺序，覆盖流式和非流式。逐次查看 `raw_answer` 和 `status`，`count` 仅解析符合约定的裸 JSON，普通文本和代码块须另行复核。截断回答的计数与完成状态分开统计。仅在本地私有目录保存原答和流式片段，不向仓库提交样本、回答、私有日志或凭据。见[本次计数报告](../../../results/responses-20261215/COUNTING.md)。

## 用原始业务模板复测 Responses 接口

适用于 [4070 Ti 业务参考组](../../../results/qwen4-video-20261214/REFERENCE-4070TI.md)的 60 图完整窗口。该流程与上面的固定十段聊天请求分开执行。只经 GPUStack 逻辑路由发请求。在同一实例上串行测量，排除其他流量和预热请求。

### 前置条件

- 方案 C 的参数为 `--max-context 33792 --prefill 4096 --ram-reserve-mib 2048 --vram-reserve-mib 700 --max-running 1 --kv int8 --drafter dflash2 --spec 8 --vision dynamic --grammar --reasoning-effort none --ple-io ram --prompt-cache 0`。保持当前 GPUStack 网关的 Host 配置，按测试计划保存并恢复原参数。
- 准备 Python 3.10+、FFmpeg 7.1、requests 和支持 Draft 2020-12 的 jsonschema。使用上文的 GPUStack 环境变量。采集 NFS 计数要求客户端运行在可读 `/proc/net/rpc/nfsd` 的权重服务器。
- `KIT` 指向经审阅且可信的外部 `Qwen4-4070Ti-repro` 目录。准备脚本会执行其中的 `request.py`，并使用 `template.json`、`prompt-60.txt` 和 `frames.json`。不将原包、视频、图像、请求体、回答或凭据提交到仓库。
- `SOURCE` 指向 [60BASE 家务样例的固定版本](https://huggingface.co/datasets/60base/korea-household-egocentric-samples/tree/3a2d7390f907bea8e3b61698071549319ba4f426)。把该版的 `LICENSE`、`videos/metadata.jsonl` 和 `videos/` 中与 `prepare_responses.py` 的 `CLIPS` 对应的 5 个 MP4 放在同一目录。使用前核对[评估许可](https://huggingface.co/datasets/60base/korea-household-egocentric-samples/blob/3a2d7390f907bea8e3b61698071549319ba4f426/LICENSE)，保留 60BASE 署名和许可。这里只用于内部推理评估。

### 执行与校验

在已登记的私有临时目录 `WORK` 下生成数据。以下命令从仓库根目录执行。分机执行时只需将生成的 5 个编号 JSON 与 LICENSE 一起放到客户端的输入目录，客户端还需要同目录的 `probe_nfs.py` 和 `bench.py`。

```sh
umask 077
python3 -B tests/deploy/qwen4_video/prepare_responses.py "$KIT" "$SOURCE" "$WORK/input"
python3 -B tests/deploy/qwen4_video/measure_responses.py "$WORK/input" "$WORK/result"
python3 -B tests/deploy/qwen4_video/summarize_responses.py "$WORK/result/metrics.jsonl" "$WORK/events.txt" "$WORK/business.csv"
```

1. 准备脚本核对视频 SHA-256。从 2.5 秒处起按 4 fps 取 60 帧，等比缩至 768 × 432，上下各补 36 像素。帧号是原模板的逻辑编号。脚本用原包生成请求并检查完整提示词，只替换服务别名。
2. 客户端每次等待 4 秒以测空闲读取增量，然后调用 `POST /v1/responses`。客户端首字取第一个非空 `response.output_text.delta`。输出目录保留临时回答供核查，指标单独写入 `metrics.jsonl`。JSON Schema 校验之外，还检查分段起点、顺序、中英文非空和证据数组非空。以上检查不能判断描述是否符合画面。
3. 汇总前从 GPUStack 对应实例日志提取本轮 `[server] images=` 与 `[server] s1 done` 行，按原顺序放到 `events.txt`。脚本逐条核对 API 与引擎计数，打印全组和去掉首条后的算术平均。核验结果后清理临时数据。

### 用单路 5070 复测完整窗口

在能读 NFS 服务端计数的控制面使用上面的依赖和鉴权方式。使用仅允许访问 `qwen4-35b-a3b-ud-q4-k-xl-5070` 的推理密钥。输入仍为原 Q4_K_XL 的 Responses 请求，按 0 开始连续编号。短批复测每窗必须有 60 张图，含短窗口的整批回放见[连续测试 150 个不同窗口](#连续测试-150-个不同窗口)。可沿用[历史回读对照](../../../results/qwen4-video-20261214/NFS-EXPERTS.md)的窗口号，依次把 009、040、044、061、072、086 六个请求复制为 0.json 至 5.json。

单路 Q4 的 [U 配置](../../../deploy/gpustack-models/models/qwen4-35b-a3b-ud-q4-k-xl-5070.yaml)每次重新加载后，先通过 GPUStack 确认实例、路由就绪且引擎已输出权重加载完成记录。用 009 预热一次，040 起的五窗全部计入验收。只在同一实例连续执行，期间监测整机可用内存，保留至少 512 MiB。预热结束至最后一窗结束（含请求间隔），按该 worker 及模型文件过滤的 NFS 读取须为 0 字节。从加载期就启动探针，用实际读取确认过滤条件生效，单独统计预热读量。若路由已经接收其他请求，不能将下列第一窗视为冷启动后的首次预热。

```sh
python3 -B tests/deploy/qwen4_video/measure_responses.py "$WORK/input" "$WORK/warm" --blackwell --count 1 --continuous
python3 -B tests/deploy/qwen4_video/measure_responses.py "$WORK/input" "$WORK/batch" --blackwell --start 1 --count 5 --continuous
```

对照 [NVFP4](../../../deploy/gpustack-models/models/qwen4-35b-a3b-nvfp4-5070.yaml) 时，切换到仅允许访问 `qwen4-35b-a3b-nvfp4-5070` 的密钥。复用同一输入目录和顺序，将两条命令中的 `--blackwell` 换成 `--nvfp4`，输出目录改为 `nv-warm`、`nv-batch`。这两个选项与 `--strata` 三者互斥。两条 5070 路径都只替换模型名，并校验完成事件中的模型名。

如需复现历史三窗预热、三窗计时的结果，分别用 `--count 3` 和 `--start 3 --count 3` 代替上述两条命令的窗口范围。该口径不用于 U 的单窗预热验收。

先确认各独立路由的唯一目标与待测部署一致。服务端总计数包括其他客户端，归因到本模型时还需用 `expert_reads.bt` 按文件采集，并核对同一模型文件的其他读者。原版 Basalt v0.11.0 的摘要使用 `pp=` 和 `tg=`，按输入和输出 token 数与客户端逐窗对齐。

### 用同一份输入验收 Strata

沿用上面的输入目录和鉴权方式。先确认待测的 GPUStack 路由已就绪。三窗对照可用下节交错抽样的前 3 份请求。

对 [Compact v3](../../../deploy/gpustack-models/strata/COMPACT-V3.md)，在 `tests/deploy/qwen4_video` 下运行。同一进程内指定新路由，保留旧测试的默认值。两个命令分别使用上文的 50 帧聊天输入与 60 帧 Responses 输入。

```sh
python3 -B -c 'import bench
bench.MODEL = "qwen4-35b-a3b-compact-v3-strata"
bench.main()' "$WORK/frames" "$WORK/compact-chat.jsonl" --count 3

python3 -B -c 'import measure_responses as m
m.STRATA_MODEL = "qwen4-35b-a3b-compact-v3-strata"
m.main()' "$WORK/input" "$WORK/compact-responses" --strata --count 3 --continuous
```

以下旧命令默认使用 `qwen4-35b-a3b-ud-q4-k-xl-strata`，仅适用于已恢复该单副本的环境。

```sh
python3 -B tests/deploy/qwen4_video/measure_responses.py "$WORK/input" "$WORK/strata-result" --strata --count 3 --continuous
```

`--strata` 在发送前只替换模型名，保留原始提示词、60 张图片、输出长度和 JSON Schema。客户端仍会独立校验返回的 JSON。检查 `metrics.jsonl` 的 `schema_ok`、`ordered`、`bilingual` 和 `evidence_present`。脚本遇到出错的请求会停止，排查后可用 `--start` 和新输出目录单独验收其余窗口。

Strata 的结构化输出会等到生成完成并校验后才发送正文。`text_deltas` 是非空正文消息数，`first_s` 是收到第一段正文的时间。引擎输入和输出的速度取自完成事件中 `timings.prompt_per_second` 和 `timings.predicted_per_second`。当 `draft_n` 大于零时，`draft_n_accepted / draft_n` 为草稿接受率。没有计时字段时保留空值。上面的 `summarize_responses.py` 依赖 Basalt-Ada 日志格式，仅用于该后端。

### 连续测试 30 个不同窗口

按 `STABILITY_PAIRS` 每行从左到右的顺序各取一个完整窗口。第一列用上述 60BASE 固定版本，第二列用 [WhissleAI 第一人称操作视频](https://huggingface.co/datasets/WhissleAI/egocentric-activity-sample/tree/4069ed2f644c2cc7d244a6060829c7f7f9ae251b)（[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)，抽帧、缩放、补边和 JPEG 编码）。将对应的 30 个 MP4 平铺到 `SOURCE`，保留 60BASE 的两份辅助文件，另存 WhissleAI 同版 README.md 为 `WH-README.md`、[含散列值的清单](https://huggingface.co/api/datasets/WhissleAI/egocentric-activity-sample/revision/4069ed2f644c2cc7d244a6060829c7f7f9ae251b?blobs=true)为 `wh.json`。分机执行时输入目录带上全部编号 JSON、LICENSE 和 WH-README.md。

```sh
umask 077
python3 -B tests/deploy/qwen4_video/prepare_responses.py "$KIT" "$SOURCE" "$WORK/input" --stability
python3 -B tests/deploy/qwen4_video/measure_responses.py "$WORK/input" "$WORK/result" --count 30 --continuous
# 按上文从 GPUStack 取出本批 30 对日志后执行
python3 -B tests/deploy/qwen4_video/summarize_responses.py "$WORK/result/metrics.jsonl" "$WORK/events.txt" "$WORK/soak.csv"
```

只在整批前后各测 4 秒空闲基线，首条记录前置基线，后续 `idle_bytes` 留空，后置基线见客户端末行。用最后的 `end` 减第一条的 `begin` 计算整批墙钟时间（秒），包含串行校验和读取下一份请求的间隔。分别统计首条、后 29 条和每 10 条的速度、延迟及 NFS 读取量，同时观察 GPUStack 的实例标识、重启计数和 worker 资源采样。发布结果前移除绝对时间与私有数据。

### 连续测试 150 个不同窗口

复用上面的可信复现包 `KIT` 和 GPUStack 逻辑入口。先检查单实例沿用方案 C，`--ram-reserve-mib 2048 --prefill 4096 --max-context 33792 --prompt-cache 0`。保留已有热实例，不单独发预热请求。使用 Python 3、FFmpeg 7.1、requests 和 jsonschema，准备约 3 GiB 的私有工作空间。

将以下固定版本的 Hugging Face 文件放入 `SOURCE`，MP4 按原文件名平铺。两份清单均为同版 API 返回的 JSON，包含每条视频的 SHA-256。可先用 `prepare_150.plan(Path(...))` 查看所需文件名。保留来源说明和许可。

- [WhissleAI](https://huggingface.co/datasets/WhissleAI/egocentric-activity-sample/tree/4069ed2f644c2cc7d244a6060829c7f7f9ae251b) 的 19 段第一人称视频和 [wh.json](https://huggingface.co/api/datasets/WhissleAI/egocentric-activity-sample/revision/4069ed2f644c2cc7d244a6060829c7f7f9ae251b?blobs=true)，遵循 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)。
- [Voxel51 选编的 Build AI Egocentric-10K](https://huggingface.co/datasets/Voxel51/Egocentric_10K_subset/tree/8a136de2d005a7041d80d2f78ac0478ce5f2fb54) 的 12 部工厂视频和 [vox.json](https://huggingface.co/api/datasets/Voxel51/Egocentric_10K_subset/revision/8a136de2d005a7041d80d2f78ac0478ce5f2fb54?blobs=true)，遵循 [Apache 2.0](https://www.apache.org/licenses/LICENSE-2.0)。

```sh
umask 077
python3 -B tests/deploy/qwen4_video/prepare_150.py "$KIT" "$SOURCE" "$WORK/built"
python3 -B tests/deploy/qwen4_video/measure_responses.py "$WORK/built/input" "$WORK/result" --count 150 --continuous
python3 -B tests/deploy/qwen4_video/summarize_responses.py "$WORK/result/metrics.jsonl" "$WORK/events.txt" "$WORK/soak.csv"
```

从 19 部家务视频和 12 部工厂视频开头各取一段，另从前 10 部工厂视频第 90 秒起各取一段。41 段均不重叠，按 4 fps 抽帧，缩放、补边后编码为 768 × 504 JPEG。每 48 张目标帧切一窗，最后一窗按剩余长度切分。前后最多各 6 张辅助帧。为对齐参考组总数，第一段工厂视频在目标区间结束后多留 6 张后文。编号按 60 fps 的逻辑时间轴从 0 起，每张加 15。每窗都用原包的 `create_request` 构造提示词和约束。程序按视频散列与起点的组合、以及有序目标帧序列分别去重，允许相邻窗口复用辅助帧。分机传输时只需发送 input 和相应来源及许可文件。

按上节方法导出 150 对日志。每条用请求中的实际图片数核对引擎日志，兼容旧版 60 图指标。复审时通过 `built/manifest.json` 中的 index 对应 `result/answer-{index}.txt` 和 `built/{clip}/{file}`，时间加 offset_s 对应原片时间，不同片段会出现相同帧号。仅私下留存选定的原始标注、对应帧和来源说明。

#### RTX 5070 的 150 窗单路对照

复用上述原始请求目录。使用仅限目标路由的推理密钥，确认模型单实例、`--max-running 1`，沿用热实例，不额外预热。[历史单路清单](https://github.com/WTaoGitHub/cybercafe-maas/blob/9f9ff010c6f8b627de60087a0fd18fc27aab0d15/deploy/gpustack-models/models/qwen4-35b-a3b-nvfp4-5070.yaml)使用 `--kv int8 --kv-pool full` 和 `--prefill 9216 --adapt-swaps 16 --ram-reserve-mib 768`。复现 2026-12-24 的历史基线时用 `--prefill 4096 --ram-reserve-mib 1024` 并省略 `--adapt-swaps`。两组都保留 `--ple-io ram`。运行以下命令，输出目录须为新路径。

```sh
python3 -B tests/deploy/qwen4_video/measure_responses.py "$WORK/built/input" "$WORK/nv150" --count 150 --continuous --nvfp4
```

使用 `--nvfp4` 或 `--blackwell` 从 0 开始回放 150 窗时，脚本先按编号拼接每个原始请求的 SHA-256 小写十六进制字符串，对拼接结果再计算 SHA-256。仅在与固定数据集一致时允许重放短窗口。整批包括 68 个 60 图窗口和 82 个较短窗口。安装 pytest、requests 和 jsonschema 后，可在仓库根目录用 `python3 -B -m pytest -q tests/deploy/qwen4_video/test_measure_responses.py` 离线检查顺序和路由校验。

通过 GPUStack 截取本轮 150 对图片与完成日志，用上面的 `summarize_responses.py` 逐条核对。对照时使用全部 150 窗，首字和整窗 P95 均取升序第 143 项。服务端总读量包含其他客户端，另用下文的 `expert_reads.bt` 针对目标权重文件计数。

<a id="rtx-5070-nvfp4-的-150-窗双路对照"></a>

#### RTX 5070 NVFP4 的 150 窗单路与双路对照

日常复测使用[正式 G48-S3 清单](../../../deploy/gpustack-models/models/qwen4-35b-a3b-nvfp4-5070.yaml)。核对 49,152 上下文、单路、`--kv-pool full --prefill 9216 --vram-elastic --vram-segment-mib 128`。按[单路复测记录](../../../results/qwen4-video-20261214/NVFP4-5070-G48-S3.md)预热，使用下方命令。

复现[历史 G 组](https://github.com/WTaoGitHub/cybercafe-maas/blob/a9a4db840fdc654453ef1186ae23623ed267d747/deploy/gpustack-models/models/qwen4-35b-a3b-nvfp4-5070.yaml)时，改用独立测试部署、`--workers 2` 和新的输出目录。在 GPUStack 核对单副本、`--max-running 2 --kv nvfp4 --kv-pool on --prefill 11232 --ram-reserve-mib 512`，每路上下文 33,792。记录加载完成时间，冷加载读量与请求期读量分开统计。

复现历史 A、B 时从上节的单路清单出发，保留单副本和 `--kv-pool full`。A 组只把 `--max-running` 改成 2，B 组在 A 的基础上把 `--kv int8` 改成 `--kv nvfp4`。两组均用 NVFP4 权重。每次重新加载后通过 GPUStack 日志确认实际参数、两个槽位和只读 NFS 挂载。沿用上节原始输入和鉴权，分别指定新的输出路径。

```sh
python3 -B tests/deploy/qwen4_video/measure_concurrent.py "$WORK/built/input" "$WORK/nv-G48-S3" --workers 1 --count 150 --nvfp4
```

`--nvfp4` 校验 150 窗整批摘要，按原顺序分配给空闲的客户端，并逐窗核对响应模型名。每轮计时前按单路 D-warm 的顺序串行预热 009、040、044、014、021、042、063、061、072、086、110、144、076、146，编号从 1 开始。预热另计。正式批次的服务端读量只取整批计数差，另用文件探针按整批起止时间统计目标权重读取。按下节方法核对并发日志，统计结构通过率时同时检查 `schema_ok`、`ordered`、`bilingual` 和 `evidence_present`，保留异常窗口。如为历史对照临时修改配置，结束后恢复测试前的部署并核验。

#### 通过 KC 公网入口单路回放 G48-S3

[replay_public.py](replay_public.py) 使用相同的摘要、预热窗口、流式 Responses 计时和结构检查。需要 requests、jsonschema、获准上传的原始请求、可调用公网模型的 Key 和私有工作目录。会产生 14 + 150 次实际计量。设置 `KC_BASE_URL` 为已核验的 HTTPS 入口（含 `/v1`），`KC_KEY_FILE` 指向本地凭据文件，`KC_KEY_SUFFIX` 为预期尾号，`RUN_ID` 为本轮唯一的非敏感前缀。

```sh
umask 077
python3 -B tests/deploy/qwen4_video/replay_public.py "$WORK/built/input" "$WORK/$RUN_ID.jsonl" "$RUN_ID"
```

只改请求中的模型名，允许响应返回公网 ID 或对应的 MaaS ID。禁止重定向，遇到 HTTP 或流错误即停。输出只在私有目录保留，按 `phase` 拆分预热和正式批，按首窗开始到末窗结束统计。使用下文的 `expert_read_latency.bt` 在 NFS 服务端独立采集指定客户端和权重文件的读量。逐窗对账时先在两台 KC 节点按凭据和公网模型筛选，再按时间匹配 MaaS 记录，核对请求数和输入、输出用量。请求编号不保证跨系统透传。

### 同一批 30 窗的并发对照

沿用 150 窗的原始输入并固定顺序。下列编号从 1 开始，对应 `built/input/{编号减一}.json`。30 个窗口中含上轮质量复核的 15 窗，合计 1,496 图次。可在私有工作目录用以下命令选出相同请求。

```sh
umask 077
python3 -B - "$WORK" <<'PY'
from pathlib import Path
import sys, shutil
work = Path(sys.argv[1])
dest = work / "replay"
dest.mkdir(mode=0o700)
order = [4, 3, 15, 9, 23, 14, 29, 40, 5, 44, 38, 59, 50, 61, 65, 70, 6, 72, 78, 86, 94, 104, 99, 107, 7, 111, 114, 119, 120, 130]
for i, window in enumerate(order):
    shutil.copyfile(work / "built" / "input" / f"{window-1}.json", dest / f"{i}.json")
PY
```

在可读 NFS 服务端计数的 GPUStack 控制面使用上述鉴权环境和依赖。核对单实例就绪后，每组设置 `N` 为当组引擎的 `--max-running`。用以下命令运行单组。脚本不修改部署。分机运行时，携带所选请求和来源许可文件。

```sh
python3 -B tests/deploy/qwen4_video/measure_concurrent.py "$WORK/replay" "$WORK/run-$N" --workers "$N"
```

- 仅对照 1、2、4、8 路。每路独立 HTTP 会话，收到完成事件并校验后立即取下一窗。30 份请求预先读入，顺序分配，完成可乱序。各组比较输入散列和 token 总数。在 GPUStack 逻辑入口发送请求，计时包括引擎及网关排队，不包含尚未提交的批内待办时间。前后各 4 秒测空闲读量。
- 将完成窗数乘 60、输入总 tokens 和输出总 tokens 分别除以首条开始到末条完成的秒数，得到窗/分钟、全卡输入与输出 tokens/s。NFS 用同一批次服务端总增量，包含其他客户端。不要相加并发请求的读量。客户端首字与整窗 P95 取升序第 29 项。
- GPUStack 采样整机及显卡已用内存。引擎 `sN done` 的完成顺序可与 HTTP 返回顺序不同，按输入输出 token 数组合及频次核对，再分别对专家命中率、草稿接受率取逐窗算术平均。保留实际槽位号分布。单路日志合并脚本不适用于并发组。
- 请求出错会停止分发，等待在途请求返回。检查 `batch.json` 的完成数、失败编号和退出码，逐条检查 `metrics.jsonl` 与原始回答。不要发布请求、回答、绝对时间或私有日志。测试结束恢复原模型参数和副本数。

### 按模型文件统计专家重复读取

适用于单个 Basalt v2 文件，要求客户端与获授权的 Linux NFS 服务端同机，测试时仅一个实例读取这个文件。使用 Python 3.10+、bpftrace 0.20.2 和带 BTF 的 nfsd 模块。先用 `bpftrace -lv 'kfunc:nfsd:__traceiter_nfsd_read_done'` 核对内核参数。去掉第一个 `__data` 后的顺序须为 rqstp、fhp、offset、len。时间戳须与 Python 的单调时钟一致。采集前登记进程和临时目录，结束时停止探针。不要提交原始事件。

在本目录运行。设 `PACK` 为 NFS 服务端的实际文件，`RUN` 为本轮独立工作目录。第一个终端启动采样并等到 READY。先在加载或预热期间确认有本模型事件，排除探针不生效。只记录设备号和 inode 均匹配的读操作。

```sh
umask 077
set -- $(python3 -c 'import os,sys
s=os.stat(sys.argv[1])
print(s.st_ino, (os.major(s.st_dev)<<20) | os.minor(s.st_dev))' "$PACK")
bpftrace -q -B line expert_reads.bt "$1" "$2" > "$RUN/events" 2> "$RUN/errors"
```

第二个终端使用前文的输入、环境变量和 GPUStack 逻辑入口。将 `INPUT` 指向按 061、072、086 顺序编号的三份请求，`MODEL` 与其 model 字段一致，`N` 为引擎并发。下例把整批计时放在两个时钟样本之间。

```sh
python3 -B - "$RUN" "$MODEL" "$INPUT" "$RUN/batch" --workers "$N" --count 3 <<'PY'
import json, sys, time
from pathlib import Path
import measure_concurrent, measure_responses
root = Path(sys.argv.pop(1))
measure_responses.BASE_MODEL = sys.argv.pop(1)
first = [time.monotonic_ns(), time.time_ns()]
measure_concurrent.main()
last = [time.monotonic_ns(), time.time_ns()]
(root / "clock").write_text(json.dumps([first, last]))
PY
```

回到第一个终端按 Ctrl+C 停止采样，检查标准错误及事件文件，存在丢事件、时钟异常或采样中断则重新测量。随后运行

```sh
python3 -B expert_reads.py "$PACK" "$RUN/batch" "$RUN/events" "$RUN/clock"
```

脚本从文件头读取 experts 段的起止偏移，按第一窗发出到最后一窗结束截取完成事件。每次读取只计与专家段相交的部分，累计字节减去这些区间的并集长度即为重复字节。统计按批次去重，包括跨窗重复及文件预读。对照 `file_bytes` 和 `server_bytes` 排查其他流量及漏采，后者覆盖整个 NFS 服务端。若没有事件且无法确认探针有效，应报告缺测。

### 区分不同 worker 的模型读取并记录服务端耗时

[文件读取计时探针](expert_read_latency.bt)用于同一权重文件被多个客户端读取时的单路复测。沿用上一节的设备号、inode、权限与时钟检查。还需核对 `nfsd_read_start` 和 `nfsd_read_done` 的前四个参数一致，并确认 NFS 服务端看到的客户端是该实例在 GPUStack 中登记的 IPv4 地址。要求小端主机、无地址转换且同一客户端没有其他任务读取该文件。

在上节的 `set --` 后执行以下命令，`WORKER_IP` 取本次副本的地址。看到事件文件中的 READY 再开始回放，结束后按 Ctrl+C 停止探针。检查标准错误，并将逐笔读取次数与字节数分别同末尾的 `@reads` 和 `@bytes` 核对。若 `@starts` 与 `@reads` 不等，或 `@unmatched`、`@empty_or_error` 非零，需单独报告差异。开始时间以请求指针和偏移为键，重复开始会覆盖前值。此时可按已核对的成功完成事件计量字节，配对时长只能作为线索，不能据此判断慢请求的原因。

```sh
ip=$(python3 -B -c 'import socket, sys; print(int.from_bytes(socket.inet_aton(sys.argv[1]), "little"))' "$WORKER_IP")
BPFTRACE_PERF_RB_PAGES=256 bpftrace -q -B line expert_read_latency.bt "$1" "$2" "$ip" > "$RUN/timed" 2> "$RUN/timed-errors"
awk '/^[0-9]+ / {print $1, $2, $3}' "$RUN/timed" > "$RUN/events"
```

每笔四列依次为完成时间、文件偏移、读取字节数、开始时间。时间单位为单调时钟纳秒。第一列减第四列是 NFS 服务端处理时间，不含网络往返或客户端等待。并行读取的区间有重叠，需要取并集后再与输出间隔比较。原始文件仅在本次工作目录内分析。

### 估算 PLE 行缓存冲突的范围

[ple_cache_bound.py](ple_cache_bound.py) 只适用于原版 Basalt v0.11.0 的 `--ple-io direct`。PLE 根据相邻 token 组合查找向量，缓存以行为单位，NFS 记录的是 4 KiB 文件页。需要 Python 3.10+、空缓存启动到回放结束的完整事件、经核对的表偏移和行宽。沿用上节客户端过滤，单个实例运行，所有读取都要经过该 NFS 服务端。先核对完成次数、字节数和丢事件记录。缺少启动阶段或多个进程混用时不可据此作淘汰判断。

在本目录运行，输入为上一节的四列事件文件或剔除第四列的完成记录。下例只适用于本项目当前 35B UD-Q4_K_XL 包，换包需要重新核对 `gguf` 段起点、`per_layer_token_embd.weight` 的相对偏移、长度和行数。

```sh
python3 -B ple_cache_bound.py "$RUN/timed" --start 24949522432 --length 11520258048 --width 72 --rows 16777216
```

算法按[八路缓存实现](https://github.com/jesdga95/basalt/blob/v0.11.0/src/ngram/ple_reader.cpp#L45-L100)将读取页覆盖的所有行映射到缓存组。每组可存八行。若组内候选超过八行，则把涉及该组的页在首次读取后的每次读取都记为可能与淘汰有关。跨页行只统计一次。结果 `candidate_rows` 是候选行总数，`possible_overflow_sets` 是可能超出八行的组数，`possible_eviction_reads` 是可能与淘汰有关的重复页读取次数。该方法包含保活读取、同一页中实际未用的行和以后才会访问的行，会高估冲突。它既不能给出真实命中率，也不能预测扩容后的耗时。

### G48-D 双路分块边界与混合长度

[boundary_d2.py](boundary_d2.py) 用上文校验过的原始 150 窗和 68 个 D2 窗口，经 GPUStack 的 Responses 路由测试每路 49,152、双路并发、`--prefill 11232` 的 NVFP4 部署。沿用 `soak_d2.py` 的依赖、环境变量 `GPUSTACK_URL` 和 `GPUSTACK_KEY_FILE`。指定临时测试模型名，三个输出目录必须不存在。

```sh
python3 -B boundary_d2.py "$INPUT" "$NEAR" "$MODEL" "$RUN/calibrate" calibrate
# 将上一步打印的整数填入 ADJ，本轮为 -5
python3 -B boundary_d2.py "$INPUT" "$NEAR" "$MODEL" "$RUN/pairs" pairs --adjustment "$ADJ"
python3 -B boundary_d2.py "$INPUT" "$NEAR" "$MODEL" "$RUN/mixed" mixed --adjustment "$ADJ" --seconds 3600
```

- 以接口返回的输入 token 为准。60 帧 D2 共 46,004 个输入 token。把前 4 帧换成同一时刻的原尺寸图，每帧减少 352 个 token，再加带说明的文本填充，得到 44,928、44,929、44,930。33,696 用同一方法替换 35 帧。其他长度使用原始窗口或完整 D2。统一输出上限 3,072。填充和帧尺寸可能影响标注，适合测资源占用和结构，不适合评价内容准确性。
- `pairs` 每轮两路都准备好才同时发送，等两路返回再发下一对。依次发 4、2、1 对上述三种相邻长度。`mixed` 按代码中的 24 项序列循环，两个客户端仅在首轮同步，之后谁完成谁取下一项。时间到后等在途请求完成。每次请求写入 `metrics.jsonl`，无自动重试。长度不符或响应未完成即停止。需要中止时在当前输出目录创建 `STOP`。
- 借用越界与模型文件回读需另行[采集与对齐](g48_diag/README.md)。使用 `compare.py --elastic-kv`，每阶段单独记录同名起止时间、NFS 完成事件与独立计数。比较实际借用起点和本次启动的实际备份起点，单看网络流量无法发现命中系统文件缓存的读取。

### G48-S1 单路混合长度

沿用上节的依赖、输入、环境变量和校准步骤。先确认 GPUStack 测试路由只有一个副本，引擎使用 `--max-running 1 --max-context 49152 --kv nvfp4 --kv-pool full --prefill 9216`。原始 150 窗使用 `measure_concurrent.py --workers 1 --count 150 --nvfp4`。校准后跳过配对阶段，使用新的输出目录运行

```sh
python3 -B boundary_d2.py "$INPUT" "$NEAR" "$MODEL" "$RUN/mixed" mixed --workers 1 --adjustment "$ADJ" --seconds 3600
```

`--workers 1` 让客户端等上一条响应结束后再取下一项，仍然使用同一组 24 项循环。省略该参数时混合回放默认双路。校准只允许单路，配对只允许双路。先检查启动日志中的 KV 分配方式，看到 `elastic KV` 并发生扩容时使用 `compare.py --elastic-kv`，不要仅根据 `--kv-pool full` 判断显存已全量分配。

### 4080 SUPER 两版 Q4 并发对照

[#130](https://github.com/WTaoGitHub/cybercafe-maas/issues/130) 的 Dynamic v3.5 使用独立的 GPUStack 鉴权路由 `qwen4-35b-a3b-ud35-q4-k-xl`。在 NFS 服务端使用同一版 `INPUT`，准备 Python 3.12、requests、jsonschema、Pillow。设置 GPUSTACK_URL 为本机 GPUStack 回环入口，GPUSTACK_KEY_FILE 指向有两条路由推理权限的临时密钥。以下命令从仓库根目录执行，RUN 为私有空目录。

```sh
T=tests/deploy/qwen4_video
PYTHONPATH="$T" python3 -B -c 'from measure_responses import verify_150
from pathlib import Path
import sys
verify_150(Path(sys.argv[1]))' "$INPUT"
python3 -B "$T/measure_concurrent.py" "$INPUT" "$RUN/current" --workers 2 --count 150 &
current=$!
python3 -B "$T/measure_concurrent.py" "$INPUT" "$RUN/ud35" --workers 2 --count 150 --ud35 &
candidate=$!
status=0
wait "$current" || status=1
wait "$candidate" || status=1
test "$status" = 0
```

先用第 19、26、33 窗双路预热。近 48K 补测用 `prepare_d2.py` 的第 2、5、6、9、12、13、16、19、20、23 窗。两批分别取原窗号减一的 JSON，按上述顺序链接到新的输入目录，文件名从 0 连续编号。按实际数量传入 `--count`，两版使用相同的子集和独立输出目录。每组检查 batch.json 中的 signature 相同、无失败，逐窗检查图数、输入 token、结构和顺序。重叠时间内的 NFS 整机计数包含另一组，须对两个模型包分别使用 `expert_reads.bt` 和 `expert_reads.py`。补测后不重启副本，将上面的命令改用新输出目录和 `--count 30`，对两版重放最初 30 窗，检查回读是否持续。测试结束清理密钥、原始回答、输入副本和采样日志。见 [EgoHome 对照](egohome_eval/README.md)。
