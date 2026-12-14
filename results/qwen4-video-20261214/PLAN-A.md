# Qwen4 视频标注方案 A 实测

2026-12-14 在同一台无盘 RTX 4080 SUPER 16 GB、32 GB 主机内存的 worker 上，通过 GPUStack 连续串行执行 3 条请求。后两条 Prefill 合计 4,233 tokens/s，Decode 合计 239 tokens/s。共享文件系统 NFS 每条平均读取 110 MB。未复现[前次测试](REPORT.md)中 Prefill 结束前数十秒的停顿，仍有少量读取。

## 配置与样本

使用 [复测脚本](../../tests/deploy/qwen4_video/README.md) 生成的前 3 组，每条 50 张图、20,540 输入 tokens，其中图片占 20,250 tokens。3 组内共 150 张不同的 JPEG，输入顺序与[基线](metrics.csv)索引 0 至 2 一致。每条自然结束，均解析到 10 段，未评分标注质量。Prompt Cache 已关闭，引擎和响应的缓存计数均为 0，无思考输出。未额外关闭视觉特征缓存。

- 模型为 Qwen4-35B-A3B UD-Q4_K_XL、BF16 视觉投影，Basalt-Ada v0.7.3-ada.2。单实例、单路、INT8 KV、DFlash2 spec 8，保持动态视觉、`--ple-io ram` 和 `--vram-reserve-mib 700`。
- 方案 A 采用 `--prefill 2048 --ram-reserve-mib 2048 --max-context 32768 --prompt-cache 0`。前次基线采用自动分块、3072 MiB 内存预留、33,792 上下文，同样关闭 Prompt Cache。两轮实际输入长度相同，不能仅凭此次数据拆分各参数的贡献。
- 本次首条是模型加载后的第一次推理，前次正式测试前另有一次预热。对比时分别列出全量和后两条。未清理系统缓存，启动加载模型的读量不计入请求。

## 逐条数据

吞吐按引擎返回的 token 数除以对应阶段的秒数计算。客户端记录第一个非空正文和流结束时间。MB 为十进制。详见[逐条计数](plan-a.csv)。

| 请求 | 输出 tokens | NFS 读取 MB | 图片处理 s | Prefill s | Prefill tokens/s | Decode tokens/s | 客户端首字 s | 端到端 s |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 935 | 1,392.1 | 10.47 | 7.19 | 2,859 | 236 | 18.26 | 22.26 |
| 2 | 818 | 175.8 | 3.34 | 4.84 | 4,241 | 230 | 8.80 | 12.38 |
| 3 | 982 | 44.1 | 2.04 | 4.86 | 4,226 | 246 | 7.21 | 11.23 |

| 范围 | Prefill 合计 tokens/s | Decode 合计 tokens/s | 平均端到端 s |
|---|---:|---:|---:|
| 前次同 3 组 | 267 | 228 | 88.78 |
| A 同 3 组 | 3,648 | 238 | 15.29 |
| 前次同第 2、3 组 | 278 | 230 | 84.84 |
| A 同第 2、3 组 | 4,233 | 239 | 11.80 |

前次 7.70 GB 的 NFS 数字来自另外一次 50 帧、最多输出 64 tokens 的定位请求，非对应 3 组的均值。本次第 2、3 条在客户端发送后的前 4 秒分别已读 165.4、42.0 MB，约占各自读量的 94%、95%。大部分读取集中在请求前段。NFS 服务端计数覆盖其他客户端，无法逐文件归因，也不能据此断言以后不会再读权重。

## 复测办法

在可读 Linux NFS 服务端计数且可访问 GPUStack 的控制机运行。按[准备说明](../../tests/deploy/qwen4_video/README.md)设置环境变量，先在 GPUStack 日志确认模型加载完成、测试参数生效、实例空闲。将 `bench.py` 和 `frames` 放到已登记的空测试目录，进入该目录执行下面的 shell 命令。每条单独启动客户端，记录请求前 4 秒的空闲读取量和整次进程的 NFS 读取增量，约每 0.25 秒采样一次。结束后按准备说明用 `summarize.py` 对齐实例日志，吞吐只用引擎计时，客户端单次时长排除空闲等待和启动 Python 的时间。

```sh
set -eu
read_count() { awk '$1=="io" {print $2}' /proc/net/rpc/nfsd; }
for i in 0 1 2; do
 a=$(read_count)
 sleep 4
 b=$(read_count)
 echo "idle $i $((b-a))"
 python3 -Bu bench.py frames "$i.jsonl" --start "$i" --count 1 &
 pid=$!
 echo "client $i $pid"
 while kill -0 "$pid" 2>/dev/null; do
   echo "$i $(date +%s.%N) $(read_count)" >>trace.txt
   sleep 0.25
 done
 wait "$pid"
 c=$(read_count)
 echo "read $i $((c-b))"
 cat "$i.jsonl" >>batch.jsonl
done
sleep 4
echo "post $(($(read_count)-c))"
```

四个空闲窗口的读取增量均为零。若希望进一步优化，可在内存预留 2048 MiB 和其他条件不变时，单独对照 `--prefill 4096`。扩大分块能减少计算批次，但可能重新触发文件回填，应同时看首字延迟和读取量。此次仅测方案 A。
