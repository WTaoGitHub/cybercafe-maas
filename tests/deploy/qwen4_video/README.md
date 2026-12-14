# 用 GPUStack 复测 Qwen4 视频标注

用于单路 OpenAI 兼容接口压测。运行会占用已部署的模型实例并产生推理计量。先确认测试时段和访问权限，使用独立的临时目录。脚本不会改模型配置。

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
