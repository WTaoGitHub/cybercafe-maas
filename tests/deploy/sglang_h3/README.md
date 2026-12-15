# SGLang Diffusion 的 H3 FL2VA W4A8 基模验证

本目录为 [#133](https://github.com/WTaoGitHub/cybercafe-maas/issues/133) 的独立基模验证保留权重清单和下载工具。只取 FL2VA 的主模型、Qwen3-VL 文本编码器、两个原版音视频编解码器（VAE）及配套配置，不加载 Pika 或 AnyFlow。

## 准备权重

在仓库根目录运行 `python3 -B tests/deploy/sglang_h3/prepare.py` 可离线打印 30 个文件名。下载需 Python 3.11 以上、`huggingface_hub` 和支持符号链接的文件系统。给模型缓存预留至少 40 GiB，并保留缓存直至测试完成。使用空的测试专属目录，将 `HF_HOME` 和 `H3_DIR` 指向各自独立的绝对路径。

```bash
python3 -B tests/deploy/sglang_h3/prepare.py "${H3_DIR:?set H3_DIR}"
```

该工具从固定提交下载 [ConvRot W4A8](https://huggingface.co/Winnougan/MiniMax-H3-INT4_Convrot_ComfyUI/tree/6387f8cd370fd8b4deaa9aa7e9e1be4d7298e7df) 和 [MiniMax H3](https://huggingface.co/MiniMaxAI/MiniMax-H3/tree/42ed227ee7df40d41602854ae760620d6eb651fe/FL2VA)，检查四个权重文件的 SHA-256，再链接至模型目录。它不会创建服务。SGLang 的两个权重覆盖参数分别取目录下的 `DIT`、`ENCODER` 文件，文件名见脚本常量。参见 [SGLang v1.0.0 量化支持表](https://github.com/sgl-project/sglang/blob/v1.0.0/docs/docs/sglang-diffusion/quantization.mdx)。

## 2026-12-15 验证中断

[H3W4-INC-001](https://github.com/WTaoGitHub/cybercafe-maas/issues/135) 记录了加载时节点心跳中断。下表为 GPUStack 对整机的采样，时间采用北京时间。上报间隔约 30 秒，观测值无法代表瞬时峰值。

| 时间 | GPU 已用 MiB | 主机已用 MiB | 进展 |
|---|---:|---:|---|
| 16:09:23 | 433 | 2557 | 加载前基线 |
| 16:15:39 | 2036 | 12055 | 主模型加载中 |
| 16:16:07 | 2036 | 21912 | 主模型已加载，开始加载文本编码器 |
| 16:16:38 | 2778 | 30256 | 最后一批有效读数 |

测试通过 GPUStack 自动选择一张 RTX 4080 SUPER，主机内存总计 31.16 GiB。镜像为 SGLang v1.0.0 CUDA 13.0，使用 comfy-kitchen 0.2.27。启用了 `--layerwise-offload-components dit,text_encoder,vae` 和 `--pin-cpu-memory false`。四份权重共约 39.26 GB，均通过哈希校验。日志确认视频主模型加载完成，未确认文本编码器加载完成。没有视频请求或引擎生成耗时。现有数据无法确定心跳中断的原因。

复测前确认节点已恢复、上一轮容器已释放，并核实主机内存余量。通过 GPUStack 的鉴权入口提交“街头摄影师”前 5 秒的首帧与末帧（原片第 0 和 119 帧），短边 480 像素、50 步、种子 2101。检查视频可解码、画面变化、首尾帧对应和音轨。耗时仅采用引擎接收请求至视频生成完成的区间。
