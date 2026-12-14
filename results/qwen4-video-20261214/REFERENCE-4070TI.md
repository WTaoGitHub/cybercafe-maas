# Qwen4-35B-A3B 视频标注参考基线｜RTX 4070 Ti 12 GB

> **引用摘要**　2026-12-08 具身视频 v1.0 首轮，单张 RTX 4070 Ti 12 GB，作业内存上限 32 GiB，本地 SATA SSD。Qwen4-35B-A3B UD-Q4_K_XL 单路处理 150 个窗口，全部有效。逐窗速度算术平均为 Prefill **5,688 tokens/s**、Decode **210 tokens/s**。客户端平均首字延迟 **5.81 秒**，平均请求耗时 **9.85 秒**。服务就绪后整批用时 **24 分 44.03 秒**。

来源为外部复现包 `Qwen4-4070Ti-repro` 的实验记录。测试日期以原始记录为准。本项目的 [4080 SUPER 初测](REPORT.md)、[方案 A](PLAN-A.md) 和 [方案 C](PLAN-C.md) 使用了不同的素材和请求格式。

## 性能与统计口径

一次请求对应一个视频窗口。Prefill 是引擎处理输入的阶段，Decode 是逐步生成输出的阶段。首字延迟（TTFT）表示从接收或发出请求到首次返回内容的时间，客户端以收到第一段文本为准。

| 指标 | 150 窗单路结果 |
|---|---:|
| 素材总时长 | 25 分 37.8 秒 |
| 冷加载时间，单独计时 | 56.3 秒 |
| 输入总量 / 平均每窗 | 3,122,594 / 20,817 tokens |
| 输出总量 / 平均每窗 | 128,522 / 857 tokens |
| 缓存输入 / 思考 tokens | 0 / 0 |
| Prefill / Decode 逐窗速度均值 | 5,688 / 210 tokens/s |
| 引擎平均 TTFT | 3.78 秒 |
| 客户端 TTFT 均值 / P95 | 5.81 / 6.96 秒 |
| 客户端请求耗时均值 / P95 | 9.85 / 13.67 秒 |

**对比吞吐时先统一算法。** 参考组先用每窗 token 数除以该窗对应阶段的秒数，再对 150 个速度取算术平均。项目早期报告用总 token 数除以该阶段总秒数，耗时长的请求权重更大。跨环境比较时应从逐条数据重算。P95 表示约 95% 的请求在该时间内达到相应节点。

专家是按输入选择执行的模型子网络。GPU 专家缓存命中率衡量解码时所需的专家权重有多少已在显存中。DFlash2 用较小的草稿模型提前预测 token，主模型验证后采纳的比例称为草稿接受率。

| 指标 | 整批原始计数 | 整批比例 | 逐窗比例算术平均 |
|---|---:|---:|---:|
| 解码阶段 GPU 专家缓存命中率 | 42,158,688 / 47,308,480 | 89.11% | 88.67% |
| DFlash2 草稿接受率 | 103,481 / 122,649 | 84.37% | 84.09% |

## 硬件与运行环境

| 项目 | 原测试条件 |
|---|---|
| GPU | 单张 RTX 4070 Ti 12 GB，显存峰值 11,741 MiB，主机到 GPU 的 PCIe 实测带宽 20.8 GB/s |
| CPU | Intel Core i7-13700KF，作业分配 8 个逻辑 CPU，AVX2，引擎自动将线程池设为 5 个线程 |
| 内存 | 物理内存 2 × 32 GB DDR4，3200 MT/s。Linux cgroup v2 将作业限制在 32 GiB，禁用交换空间，作业峰值 28.55 GiB |
| 系统与磁盘 | Ubuntu 24.04.5 LTS，本地 Samsung 870 SATA SSD，LVM / XFS。模型和输入 ZIP 已复制到本地，启动前确认文件驻留页为 0 |
| 权重放置 | GPU 专家缓存自动分配 3,651 个槽位，未加载专用专家配置。约 10.7 GiB 的 PLE 表采用引擎自动选择的 `direct` 模式 |

PLE 表按输入 token 组合查找模型所需的向量。`direct` 模式在推理时按需读盘。参考组有本地 SSD，而无盘 worker 读取共享权重文件会经过网络。另需注意，参考机有 64 GB 物理内存，系统和其他进程可使用作业限额之外的内存。整机仅有 32 GB 时，系统也需要从这部分内存中分配空间。

## 引擎、模型与启动参数

| 组件 | 固定版本 | 构建或转换要点 |
|---|---|---|
| Basalt-Ada | [`45fdef3656ee`](https://github.com/KurrynDev13/Basalt-Ada/tree/45fdef3656ee1d90ce37b7328897f4b2dfbc6b13) | CUDA 13.0，Release，CUDA 架构 89，`BASALT_MODELS=qwen4exp`，包含 `basalt` 和 `basalt-vision` |
| Unsloth Qwen4-35B-A3B-GGUF | [`85a51187d937`](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF/tree/85a51187d937d87d799be9a10fa30732ee31432c) | UD-Q4_K_XL 双分片，视觉投影 `mmproj-BF16.gguf`，主模型输出头 Q6_K，全词表评分 |
| RadixArk DFlash2 | [`162f0a55c9d0`](https://huggingface.co/RadixArk/Qwen4-35B-A3B-Dflash2/tree/162f0a55c9d0649a91eaf7d4514df15f6c5c95c8) | 合入 `config.json` 和 `model.safetensors` 对应的草稿模型，原任务逐一核验 85 个草稿张量 |

原 `serve.sh` 的推理参数如下，省略机器路径、监听地址和接口别名。上下文上限为 33,792 tokens，单槽运行。KV 缓存保存已处理 token 的注意力中间结果，采用 INT8 以减少显存占用。Prompt Cache 控制跨请求复用输入处理结果，本次关闭。`spec 8` 每轮最多提议 7 个 token。

```text
--vision dynamic --grammar --kv int8 --parallel 1
--max-context 33792 --prompt-cache 0 --reasoning-effort none
--drafter dflash2 --spec 8 --vram-reserve-mib 320
```

脚本未显式指定 Prefill 分块大小、主机内存预留或 PLE 模式。复现包未记录实际采用的分块大小。原模板中的 `Qwen3.8-27B-Uncensored` 是历史接口别名，实际加载的权重为 Qwen4-35B-A3B。

## 视频窗口与请求

41 段 60 fps 视频，每 15 帧取一张，即每秒 4 张。每窗标注 12 秒，尾窗按实际时长截取。前后各取最多 1.5 秒的辅助帧，帮助判断跨窗口的连续操作。

| 帧角色 | 完整窗口 | 整批图次 |
|---|---:|---:|
| 前文 `context_before` | 6 | 654 |
| 目标 `target` | 48 | 6,166 |
| 后文 `context_after` | 6 | 660 |
| 合计 | **60** | **7,480** |

**完整窗口有 60 张，整批平均每窗 49.87 张。** 所有图片均为 768 × 504 JPEG，按时间顺序以 Base64 data URL 提交。只标注摄像机佩戴者在目标范围内的操作，按操作变化动态分段。每段输出起始帧、中英文标题和描述、观察状态、证据帧及置信度。

| 请求项 | 原始设置 |
|---|---|
| 接口 | 每窗一次 `POST /v1/responses`，`stream=true`，`store=false` |
| 采样与输出 | `temperature=0`，`top_p=1`，`seed=42`，`max_output_tokens=8192`，`chat_template_kwargs.enable_thinking=false` |
| 结构化输出 | `text.format.type=json_schema`，名称 `AutoLabelLabObservationsV3`，`strict=false`。引擎开启 `--grammar`，用语法约束生成的 JSON |
| 帧引用 | `request.py` 将范围和帧角色追加到提示词，按当前窗口更新起始帧和证据帧的可选编号。首段从第一张目标帧开始 |

## 来源与复现边界

原包的 `README.md` 记录环境和汇总结果，`serve.sh`、`convert.sh`、`SHA256SUMS` 记录启动和权重转换条件。`prompt.txt`、`prompt-60.txt`、`frames.json`、`template.json` 和 `request.py` 描述完整窗口的请求构造。原包未附视频、JPEG、模型权重或逐窗计时日志，无法仅凭这些文件重放原批次或独立复核 P95。

原记录中合并 DFlash2 后的模型包为 **38,310,587,065 字节**，SHA-256 为 `18d7b9d69ea93c30348177193c7407b60748adf4798a361d6ab6fdcbed6e5d52`。本项目[已部署模型包](https://github.com/WTaoGitHub/cybercafe-maas/issues/130#issuecomment-7688159277)的校验值不同。引用结果时请同时注明模型版本、作业内存限额、本地存储、窗口分布和统计口径。
