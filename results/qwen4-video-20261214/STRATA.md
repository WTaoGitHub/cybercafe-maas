# Strata 单卡视频标注验收

2026-12-14，GPUStack 在一台无盘 RTX 4080 SUPER 16 GB、32 GB 内存的 worker 上启动 [Qwen4-35B-A3B UD-Q4_K_XL 的 Strata 实例](../../deploy/gpustack-models/strata/README.md)。六个窗口串行完成，实例重启 0 次。**当前建议保留 Basalt-Ada 方案 C 作为主用配置。** 与目标负载最接近的三组 50 帧样本，Strata 平均每窗 26.76 秒，方案 C 的历史记录为 10.25 秒。本次仅验证运行和输出结构，未做标注语义评分或长时间稳定性测试。

## 50 帧的延迟差距

三组画面、聊天提示词和 1,200 tokens 输出上限与[方案 C](PLAN-C.md)一致。每窗输入 20,540 tokens，平均输出 875 tokens，接近目标的 20,817 / 857。三条均自然停止，能解析到 10 段，思考与提示缓存命中均为零。

| 后端 | 平均输出 tokens | 平均处理输入 s | 平均生成 s | 平均客户端首字 s | 平均端到端 s | 每窗 NFS 读取 MB |
|---|---:|---:|---:|---:|---:|---:|
| Strata | 875 | 7.03 | 16.84 | 9.91 | 26.76 | 665 |
| [Basalt-Ada 方案 C](plan-c.csv) | 945 | 3.98 | 4.07 | 6.11 | 10.25 | 151 |

处理输入（Prefill）是模型读取提示词和图像特征的阶段。生成（Decode）是模型逐步输出标注的阶段。Strata 平均每窗多用 16.51 秒，其中生成阶段多用 12.77 秒，约占 77%。因此选型时应重点看生成耗时。两组输出长度不同，Strata 本轮平均少输出约 70 tokens。

NFS 是 worker 读取共享权重的网络文件系统。Strata 这三窗读取量从 1,017 MB 降到 383 MB，同时生成速度从 36.0 升到 76.5 tokens/s。服务器计数汇总了所有客户端，无法从这些数据认定哪一个文件或哪项配置造成延迟。两轮均使用 4080 SUPER，未控制为同一台 worker 或相同的缓存状态。

## 60 帧的业务模板

使用[原始业务模板](REFERENCE-4070TI.md)和[4096 分块对照](PREFILL-8192.md)的前三个窗口，串行走 `/v1/responses`。三窗的 JSON Schema、起点与顺序、中英文非空、证据非空检查均通过。思考和缓存输入计数为零。各窗原始指标见 [strata.csv](strata.csv)。

| 窗口 | 输入 tokens | 输出 tokens | 分段 | 处理输入 s | 生成 s | 首段正文 s | 端到端 s |
|---|---:|---:|---:|---:|---:|---:|---:|
| 1 | 26,820 | 766 | 1 | 54.18 | 13.26 | 70.68 | 70.71 |
| 2 | 26,820 | 1,357 | 5 | 6.10 | 19.19 | 27.90 | 27.94 |
| 3 | 26,820 | 734 | 1 | 6.15 | 6.64 | 15.30 | 15.32 |

- 三窗平均耗时 37.99 秒，后两窗平均 21.63 秒。首窗的处理输入阶段用时最长。相同三个样本的 [Basalt-Ada 历史记录](prefill-8192.csv)中，4096 分块平均用时 11.71 秒，平均输出 810 tokens。Strata 本轮平均输出 952 tokens。
- Strata [把 JSON Schema 写入提示词并校验答案](https://github.com/Niko1221/Strata/blob/v0.2.30/terminal/serve/structured.py)。相同请求在两个引擎的输入计数分别为 26,820 和 24,884，相差 1,936 tokens。上下文同时容纳输入与输出，33,792 减去 26,820 只剩 6,972。Strata 还预留了 8 个位置，三窗的日志都显示输出上限由 8,192 收紧到 6,964。均未触顶。
- 在这种结构化输出模式下，Strata [校验后再发送正文](https://github.com/Niko1221/Strata/blob/v0.2.30/terminal/serve/responses.py)。每次流式请求只有一个非空正文事件，首段与结束相差约 0.02 至 0.04 秒。首段时间包含了几乎全部生成耗时。

## 运行证据与复测

[部署清单](../../deploy/gpustack-models/models/qwen4-35b-a3b-ud-q4-k-xl-strata.yaml)使用独立的 `authed` 路由，单实例，权重 100。GPUStack 回读为 active。匿名聊天请求被拒绝，授权文本请求返回正确答案。33,792 上下文，分块 4,096，INT8 缓存已处理 token 的中间状态，BF16 视觉模块，关闭思考和跨请求提示缓存。DFlash2 先提议后续 token，再由主模型验证。按完成事件合计，60 帧组采纳 2,213 / 3,035，50 帧组采纳 1,706 / 2,808。本次未关闭 DFlash2 做对照，无法量化它自身的加速比。

GPUStack 采样的整卡显存最高 15,664 MiB，总量 16,376 MiB。worker 主机内存最高采样 20,228.7 MiB。约每 2.5 秒读取一次，可能重复上次上报值。引擎为常用的专家子网络分配了 4,595 个显存槽位，合计 8.94 GiB。采样上限不足以推断瞬时峰值、可增加的并发量或满上下文稳定性。

1. 按[复测说明](../../tests/deploy/qwen4_video/README.md#用同一份输入验收-strata)准备原模板的前三窗。素材取自 60BASE 和 WhissleAI，按说明保留原许可和署名。先运行一条短文本验收，再用 `--strata --count 3 --continuous` 运行 60 帧组。首窗是实例首次多图推理。
2. 保持实例运行，按[聊天样本说明](../../tests/deploy/qwen4_video/README.md#运行)准备 H3 前三组。进入 `tests/deploy/qwen4_video`，使用下列命令。每条开始前留 4 秒测空闲读量。只保存去除画面和正文后的指标。该组之前已完成 60 帧组，两个接口之间不比较速度。
3. 客户端从发送请求计到首段非空文本及流结束。引擎速度取 `timings`，草稿计数取 `draft_n` 和 `draft_n_accepted`。取 GPUStack 实例日志的专家缓存命中率，与每条输入、输出和计时核对。NFS 读取增量取请求前后的服务端累计字节数之差，采样方法见[方案 A](PLAN-A.md#复测办法)。

```sh
for i in 0 1 2; do
  sleep 4
  python3 -B -c 'import bench
bench.MODEL = "qwen4-35b-a3b-ud-q4-k-xl-strata"
bench.main()' "$WORK/frames" "$WORK/strata-$i.jsonl" --start "$i" --count 1
done
```
