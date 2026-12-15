# Qwen4-35B-A3B UD-Q4_K_XL 的 Strata 部署

2026-12-15 已切换到 [Compact v3](COMPACT-V3.md)。本页记录旧版的单副本运行方式。其清单现默认为零副本，回退时通过 GPUStack 恢复。

[模型清单](../models/qwen4-35b-a3b-ud-q4-k-xl-strata.yaml)和[后端](../backends/strata-qwen4-custom.yaml)使用独立的 GPUStack 鉴权路由 `qwen4-35b-a3b-ud-q4-k-xl-strata`。单卡自动调度，单路，上下文 33,792，关闭思考和跨请求提示缓存。复现时保留本目录的 [run.json](run.json) 与准备好的权重在同一目录。已有完整文件集时可跳过转换。

## 准备文件

使用 [Strata v0.2.30](https://github.com/Niko1221/Strata/releases/tag/v0.2.30) 的 Linux x86_64 组件 0.1.79。控制包为 `strata-control-0.1.79-linux-x86_64.tar.gz`，引擎包为 `strata-q4-lite-0.1.79-linux-x86_64-cuda-cuda13.tar.gz`。镜像内的目录分别为 `/opt/control`、`/opt/engine`。运行程序为 `strata` 和 `strata-vision`。CUDA 13 组件包含 Ada 的计算架构 8.9。镜像额外包含 jsonschema 4.26.0，供服务端按完整 JSON Schema 校验。

主权重和 BF16 视觉模块取自 [Unsloth](https://modelscope.cn/models/unsloth/Qwen4-35B-A3B-GGUF/files?Revision=0cf55b45d14d0748b18b60b317acef3f8acf6091)，草稿模型取自 [RadixArk](https://modelscope.cn/models/RadixArk/Qwen4-35B-A3B-Dflash2/files?Revision=16015839bf4aeba5744c1e8124d600c957d67210)。文件散列与[参考版本](../../../results/qwen4-video-20261214/REFERENCE-4070TI.md)对应。准备独立工作目录，将以下原文件平铺到 `RAW`，令 `CONTROL` 指向解压的控制包、`OUT` 指向新建空目录、`RUN_JSON` 指向本目录中的配置。均使用绝对路径。保留源文件、镜像和转换结果需要约 80 GB 空余空间。

```sh
set -eu
cd "$RAW"
sha256sum -c <<'SUMS'
c70ce391c1a6bb464837e52c5c5648292cb48b7ab38fb01b2238ed0676b97cb8  Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf
419b93856e79a6f2338160d98d3b6b75042c57786af92c3010405b7b808dc4b4  Qwen4-35B-A3B-UD-Q4_K_XL-00002-of-00002.gguf
db3ccef727493272bd338ca87a3e186caaf5fe442118de1c561f7e07ac15a70e  mmproj-BF16.gguf
62812584d0cb5a1824a8141d7996cd546a97df952fe785a8e6e0c07e96a0801f  config.json
50dd263ecee4e8e8ec26c1a7c3d3b9630450305483c35cad2f4b60cb7ad3dc9d  model.safetensors
SUMS
cd "$CONTROL"
py=./python/bin/python3
"$py" -B tools/qwen4_split_gguf.py --gguf "$RAW/Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf" --out "$OUT/trunk40.gguf"
"$py" -B tools/iq_pack.py --gguf "$OUT/trunk40.gguf" --out "$OUT/pack" --compat-bf16
"$py" -B tools/dflash2_pack.py "$RAW/model.safetensors" "$RAW/config.json" "$OUT/df2.pack" --q4_0 --q4_0-selector
"$py" -B -c 'import sys
from pathlib import Path
from strata_control.qwen4_family import write_uniform_profile
write_uniform_profile(Path(sys.argv[1]))' "$OUT/profile.bin"
cp "$RAW/Qwen4-35B-A3B-UD-Q4_K_XL-00002-of-00002.gguf" "$OUT/ple.gguf"
cp "$RAW/mmproj-BF16.gguf" "$RUN_JSON" "$OUT/"
cd "$OUT"
echo '5998c27230a728413d0011a3f9522ea9f856b1ccd8d7f078c4a3335b62ff008b  df2.pack' | sha256sum -c -
test -s pack/tokenizer/vocab.json
test -s pack/native_experts.txt
```

第一分片拆成 40 层主干，原有预测层不参与运行。本次兼容转换对 302 个张量做了舍入，详见 `pack/conversions.json`。第二分片是按输入 token 组合查向量的 PLE 表。完整运行文件约 37.59 GB。无盘 worker 通过网络读文件，配置用 `--ple-io ram` 尽量避免逐行远程读取。`--resident-experts` 让主机内存保留显存缓存之外的专家，内存不足时引擎可能退回文件映射。DFlash2 先预测后续 token，再由主模型验证。只启用这一种草稿模型，加载失败时不切换至 MTP。

## 部署与验收

让 worker 和容器从 `/srv/maas/models/qwen4-35b-a3b-ud-q4-k-xl-strata/` 读取完整文件集。确认运行用户 10001 能遍历目录并读取文件。通过[部署入口](../README.md#预览创建验收)预览后应用，等待路由目标 active。推理统一经 GPUStack 对外鉴权，Strata 本身未设置独立密钥。生产使用前需确认内网策略将推理端口的访问限制在授权服务范围内。配置禁用了远程图片抓取，验收用内嵌 JPEG。

检查 GPUStack 实例日志中的 `context 33792 tokens, images on`，确认授权访问 `/v1/models` 能看到模型，匿名调用 `/v1/chat/completions` 返回 401。读图器加载失败时文本服务仍可能正常，因此还要运行[多图结构化请求](../../../tests/deploy/qwen4_video/README.md#用同一份输入验收-strata)。Strata 会把 JSON Schema 加入提示词。当输入与请求的输出上限之和超过容量时，默认会缩小输出上限。首个 60 图样例的输入为 26,820 tokens，日志显示输出上限从 8,192 降至 6,964。验收及与 Basalt-Ada 的比较见 [#131](https://github.com/WTaoGitHub/cybercafe-maas/issues/131)。
