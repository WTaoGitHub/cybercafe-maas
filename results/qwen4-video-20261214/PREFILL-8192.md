# 4080 SUPER 无盘 worker 的 Prefill 分块对照

2026-12-14，**保留方案 C 的 4096 上限，不扩大 8192 测试**。8192 的三窗平均 Prefill 下降 40.2%，端到端耗时增加 94.6%，NFS 读取量为同期 4096 的 6.59 倍。两批各 3 条请求全部自然结束，输入缓存和思考计数均为零，结构和字段校验通过，实例重启均为零。未测 auto。

## 同批素材对照

| 分块上限 | Prefill tokens/s | Decode tokens/s | 客户端首字 s | 端到端 s | NFS 总读取 GB | 最高显存采样 MiB |
|---|---:|---:|---:|---:|---:|---:|
| 4096 复测 | 4,945 | 346.6 | 9.26 | 11.71 | 1.129 | 15,563 |
| 8192 | 2,959 | 341.7 | 20.18 | 22.79 | 7.439 | 15,959 |

[逐窗 CSV](prefill-8192.csv) 中同一窗口编号对应同一份请求。下表的每一对数值按 4096 → 8192 排列。

| 窗口 | 图片处理 s | Prefill tokens/s | 首字 s | 端到端 s | NFS MB |
|---|---:|---:|---:|---:|---:|
| 1 | 7.03 → 10.83 | 4,321 → 2,168 | 13.64 → 23.00 | 16.86 → 26.51 | 815 → 2,555 |
| 2 | 2.01 → 2.00 | 4,981 → 870 | 7.30 → 30.89 | 9.30 → 33.07 | 235 → 4,517 |
| 3 | 2.02 → 2.03 | 5,534 → 5,840 | 6.84 → 6.65 | 8.97 → 8.79 | 80 → 367 |

两次启动加载 33.2 GiB 权重分别用时 209.1 秒（8192）和 209.4 秒（4096）。首窗图片处理都有额外耗时。排除首窗后，4096 和 8192 的平均图片处理均约 2.0 秒，平均端到端仍分别为 9.13 和 20.93 秒。上轮 4096 前三窗总读取 0.686 GB，本轮复测为 1.129 GB，差异主要来自首窗。表中统一使用本轮复测作为对照。

## 瓶颈与适用范围

第 2 窗最能定位差异。8192 的引擎输入处理耗时 28.6 秒，比 4096 的 5.0 秒多 23.6 秒，与客户端首字增加的 23.60 秒相符。由此可以把主要回退定位在 Prefill。8192 这一批超过 99.9% 的 NFS 读量在首字前采到，前后两批各自的 4 秒空闲基线均为零。

[引擎的单卡分块规则](https://github.com/KurrynDev13/Basalt-Ada/blob/v0.7.3-ada.2/include/basalt/prefill/chunk_plan.hpp#L22-L46)先按上限确定最少块数，再将平均块长向上对齐到 256。24,884 个输入 tokens 需要 4 块，每块平均 6,221，对齐到 6,400。第 2 窗日志依次报告 6,400、12,800、19,200 和 24,883 的进度，与此一致。4096 上限按同一公式预计分 7 块，常规块长 3,584，未从日志逐块确认。

较大的分块需要更多临时显存。[单路输入处理代码](https://github.com/KurrynDev13/Basalt-Ada/blob/v0.7.3-ada.2/src/models/qwen4exp/serve/prompt_read.cpp#L290-L355)允许借用用于存放专家权重的显存槽位，归还时可能从模型文件补回权重。在无盘环境中，这条路径可能让部分网络读取落到首字前。计数覆盖所有客户端，缺少逐文件归因。第 3 窗 8192 还快了 0.18 秒，说明回退存在波动。每组只测一次，不能据此量化长期差距或断定所有读量都来自权重回填。

## 复测方法与口径

在同一台无盘 RTX 4080 SUPER 16 GB、32 GB 内存的 worker 上通过 GPUStack 各启动一个全新实例，依次测试 8192、4096，始终单副本。以[方案 C 清单](../../deploy/gpustack-models/models/qwen4-35b-a3b-ud-q4-k-xl.yaml)为准，只改 `--prefill`。上下文 33,792，INT8 KV，BF16 视觉，DFlash2 spec 8，内存预留 2,048 MiB，显存预留 700 MiB，关闭思考和 Prompt Cache。两批之间不清系统缓存，不单独预热。

使用[上轮 30 窗](STABILITY-30.md)的前 3 窗，取自 60BASE 和 WhissleAI，授权与抽帧说明见[复测步骤](../../tests/deploy/qwen4_video/README.md#连续测试-30-个不同窗口)。沿用原始业务模板，每窗 60 张图，24,884 输入 tokens，其中图像 23,040。只需准备 `STABILITY_PAIRS` 第一对和第二对的第一项。也可生成完整 30 窗后直接取前三项。两次测量复用相同的 3 份请求文件，按编号串行调用 GPUStack Responses 接口，不保存到服务端。每组单独取对应实例的 3 对日志，按原流程用 `summarize_responses.py` 校验。

按窗口取算术平均，首字指首段非空正文，耗时不含模型加载及前后各 4 秒空闲采样。NFS 是 worker 通过网络访问的共享存储，读量为 Linux 服务端累计计数在请求期间的增量，MB 和 GB 按十进制换算。另在测量进程中每 0.2 秒读取同一计数，以采样区间结束时间划分首字前后，边界附近可能有约一个采样间隔的误差。CSV 的 first_read_s 和 last_read_s 为首次、末次观察到正增量时相对请求发出的秒数。GPUStack 资源读数约每 2.4 秒采集一次，可能重复上次上报值，最高采样不代表瞬时峰值。

复用采样方式时在控制面客户端运行以下命令。按上文链接配置环境变量，`INPUT` 指向含编号 JSON 的目录，`RUN` 指向每个分块独立的私有空目录，两个路径均使用绝对路径。在含测量脚本和依赖模块的目录中执行。采样文件仅用于本次核验。

```sh
umask 077
python3 -Bu - "$INPUT" "$RUN/result" --count 3 --continuous <<'PY'
import sys, threading, time
from pathlib import Path
from probe_nfs import read_bytes
from measure_responses import main

stop = threading.Event()
def sample():
    with (Path(sys.argv[2]).parent / "nfs.csv").open("x") as out:
        while True:
            print(time.time(), read_bytes(), sep=",", file=out, flush=True)
            if stop.wait(0.2):
                return

thread = threading.Thread(target=sample)
thread.start()
try:
    main()
finally:
    stop.set()
    thread.join()
PY
```
