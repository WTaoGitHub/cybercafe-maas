# 按清单部署 GPUStack 模型

从 [#129](https://github.com/WTaoGitHub/cybercafe-maas/issues/129#issuecomment-7686670208) 对应的测试环境归档，2026-12-14 核对 GPUStack v2.2.3。每次用 [apply.py](apply.py) 选择一份 `models/<名称>.yaml`，自动加载同级目录 `backends/<后端名>.yaml`。新环境通过 GPUStack 原生管理 API 创建服务。只创建缺失资源，已有对象配置不一致时停止。

## 选择部署

表中为源环境就绪数/目标数。默认保留目标数。**首次创建时**可加 `--replicas 1` 启动已停用的模型，或 `--replicas 0` 先登记配置。已创建模型后，扩缩容使用 GPUStack 管理面。不要在容量不足的目标集群一次启动全部模型。

| 部署清单 | 源副本 | 目标环境需要准备 |
|---|---|---|
| [qwen4-35b-a3b-ud-q4-k-xl](models/qwen4-35b-a3b-ud-q4-k-xl.yaml) | 1/1 | [4080 SUPER P6](#4080-super-p6)，[Basalt-Ada v0.11.0-ada.4](backends/basalt-ada-0114-custom.yaml)，每路 49,152 token、双路并发。沿用已合入 BF16 视觉投影和 DFlash2 的 [模型包](https://github.com/WTaoGitHub/cybercafe-maas/issues/130#issuecomment-7688159277) |
| [qwen4-35b-a3b-ud35-q4-k-xl](models/qwen4-35b-a3b-ud35-q4-k-xl.yaml) | 1/1 | [Dynamic v3.5 独立对照](#dynamic-v35-独立对照)，4080 SUPER P6，双路各 49,152。仅 GPUStack 鉴权路由，不加入 MaaS 目录。 |
| [qwen4-35b-a3b-ud-q4-k-xl-5070](models/qwen4-35b-a3b-ud-q4-k-xl-5070.yaml) | 1/1 | GPUStack 2.3.1，[原版 Basalt v0.11.0](backends/basalt-blackwell-custom.yaml)，复用上行只读 NFS 权重。按 `gpu-model=5070` 自动选卡，单路 33,792，采用 [U 配置](../../results/qwen4-video-20261214/BLACKWELL-5070-U-TUNING.md)。GPUStack 申请显存 11.5 GiB、主机内存 28 GiB，Basalt 预留显存 192 MiB、主机内存 512 MiB。`--ple-io ram --kv nvfp4 --kv-pool full --prefill 2048 --adapt-swaps 0`，关闭媒体缓存和视觉特征缓存。独立同名鉴权路由，不加入 Ada 路由或 MaaS 目录。每次重新加载后需单独做[一窗 60 图预热与回读验证](../../tests/deploy/qwen4_video/README.md#用单路-5070-复测完整窗口)。清单不会自动发起预热。 |
| [qwen4-35b-a3b-nvfp4-5070](models/qwen4-35b-a3b-nvfp4-5070.yaml) | 1/1 | [Basalt 官方 NVFP4](https://huggingface.co/jesdga/Qwen4-35B-A3B-Basalt/blob/main/Qwen4-35B-A3B-NVFP4.basalt)，**默认采用 G48-S3 单路配置**，使用 [Basalt v0.11.0-cu130](backends/basalt-blackwell-custom.yaml)，按 `gpu-model=5070` 自动选卡。单副本上下文 49,152，`--max-running 1 --kv nvfp4 --kv-pool full --prefill 9216 --vram-elastic --vram-segment-mib 128`。沿用 CUDA 按需加载和 `--ple-io ram`。[S3 回放](../../results/qwen4-video-20261214/NVFP4-5070-G48-S3.md)结构通过 150/150，回放期间权重回读 0 B。独立鉴权路由，MaaS 使用 `Qwen4-35B-A3B-Lite-EDL-NVFP4`，[Chat 和 Responses](../../docs/api/MULTIMODAL.md) 共用 1 路。[旧 G 组双路基线](../../results/qwen4-video-20261214/NVFP4-5070-G-REPLAY.md)。部署见 [#164](https://github.com/WTaoGitHub/cybercafe-maas/issues/164) |
| [qwen4-35b-a3b-ud-iq4-xs](models/qwen4-35b-a3b-ud-iq4-xs.yaml) | 1/1 | [独立 Basalt-Ada v0.7.3-ada.5 后端](backends/basalt-ada-0735-custom.yaml)，[转换和复测](#iq4-xs) |
| [qwen4-35b-a3b-compact-v3-strata](models/qwen4-35b-a3b-compact-v3-strata.yaml) | 0/0 | [Compact v3 的转换与验收](strata/COMPACT-V3.md)，主引擎、Q4 查找表、视觉和 DFlash2 |
| [qwen4-35b-a3b-ud-q4-k-xl-strata](models/qwen4-35b-a3b-ud-q4-k-xl-strata.yaml) | 0/0 | [旧版 Strata 运行配置及文件准备](strata/README.md)，保留用于回退 |
| [qwen3.5-9b-fp8](models/qwen3.5-9b-fp8.yaml) | 1/1 | [只读 NFS 权重与校验](#qwen35-9b-fp8)，vLLM 0.34.0-r2，MaaS Chat 与 Responses 文本 |
| [qwen3.5-9b-nyamkhuu-fp8-5070](models/qwen3.5-9b-nyamkhuu-fp8-5070.yaml) | 1/1 | [nyamkhuu/Qwen3.5-9B-FP8](https://huggingface.co/nyamkhuu/Qwen3.5-9B-FP8/tree/c31ae5743607c99022f354555553aee8cea126c2)，完整快照见下方 [5070 部署说明](#qwen35-9b-5070)。独立鉴权路由 |
| [qwen3.5-9b-redhat-nvfp4-5070](models/qwen3.5-9b-redhat-nvfp4-5070.yaml) | 1/1 | [RedHatAI/Qwen3.5-9B-NVFP4](https://huggingface.co/RedHatAI/Qwen3.5-9B-NVFP4/tree/b75c54aad557742100efb3c1044ea79e65d48c65)，完整快照见下方 [5070 部署说明](#qwen35-9b-5070)。独立鉴权路由 |
| [qwen3.5-4b](models/qwen3.5-4b.yaml) | 0/0 | 共享权重目录，vLLM 0.22.1-r1 |
| [minicpm5-15b-a2.5b-q4-k-m](models/minicpm5-15b-a2.5b-q4-k-m.yaml) | 0/0 | ModelScope 指定 GGUF 文件、GHCR 的 llama.cpp 镜像，[源验收](https://github.com/WTaoGitHub/cybercafe-maas/issues/106) |
| [maas-ocr](models/maas-ocr.yaml) | 0/0 | PP-OCRv4 权重随镜像，须提供清单中 image-contained/model 标记，MaaS 别名 ocr.default。[后端](backends/MaaS-Baremetal-OCR-custom.yaml)使用 `/health` |
| [ovisocr3](models/ovisocr3.yaml) | 0/0 | [OvisOCR3 权重](../ovisocr3/README.md)，MaaS 别名 ocr.ovisocr3。旧后端需先在 GPUStack 设置 [启动健康检查 `/health`](../../results/ovisocr3/20261218-cold-start/REPORT.md#live-fix) 再比对清单 |
| [unlimited-ocr-2-nfs](models/unlimited-ocr-2-nfs.yaml) | 0/0 | [Unlimited 权重](../unlimited-ocr-2/README.md)，MaaS 别名 document.unlimited-ocr-2 |
| [phai-m1-pilot](models/phai-m1-pilot.yaml) | 0/0 | [Phai 权重和工作流](../phai-m1/README.md)，distilled INT8 |
| [phai-m1-dev-int8](models/phai-m1-dev-int8.yaml) | 0/0 | dev INT8 文件集及 SHA256SUMS |
| [phai-m1-w4a8](models/phai-m1-w4a8.yaml) | 0/0 | distilled W4A8 文件集及 SHA256SUMS |
| [minimax-h3-fl2va-int4](models/minimax-h3-fl2va-int4.yaml) | 1/1 | [Tela FL2VA](../tela-h3/README.md)，目标 worker 本地缓存，必须指定目标卡 |
| [minimax-h3-fl2va-int4-pika-6step](models/minimax-h3-fl2va-int4-pika-6step.yaml) | 1/1 | 共享 FL2VA Pika 六步文件集 |
| [minimax-h3-ref2va-int4-anyflow-4step](models/minimax-h3-ref2va-int4-anyflow-4step.yaml) | 0/0 | 共享 Ref2VA AnyFlow 四步文件集 |
| [minimax-h3-ref2va-int4-pika-6step](models/minimax-h3-ref2va-int4-pika-6step.yaml) | 0/0 | 共享 Ref2VA Pika 六步文件集 |

### 4080 SUPER P6

[上线验收](../../results/qwen4-video-20261214/ADA-4080S-P6-LIVE.md) · [两台机器的 150 窗回放](../../results/qwen4-video-20261214/ADA-4080S-P6-P0.md)

1. 核对 UD-Q4_K_XL 模型包的 SHA-256 为 `dba365e090735ae673ea8f5e549df14061c7a5d22c940a105f1dded7834dc669`。下载 [Basalt-Ada Linux x64 发行包](https://github.com/KurrynDev13/Basalt-Ada/releases/download/v0.11.0-ada.4/basalt-v0.11.0-ada.4-linux-x64.tar.gz)，核对 SHA-256 为 `0258247fa0a26674d17897e8fc4cff3ed19ba062d4b3d620472878fd556a3c6c`。在 NFS 权重根目录新建 `basalt-ada-v0.11.0-ada.4-linux-x64`，解包时去掉一层顶级目录，保留可执行权限。确认容器内 UID 10001 能从只读挂载执行 `/srv/maas/models/basalt-ada-v0.11.0-ada.4-linux-x64/bin/basalt`。
2. 独立后端复用 Basalt v0.11.0 CUDA 13.0 镜像中的依赖，实际启动 NFS 上的 Ada 版。GPUStack 仅按 `gpu-model=4080-super` 自动调度。单副本双路，`--ple-io ram --kv int8 --prefill 7680 --ram-reserve-mib 320 --vram-reserve-mib 448`。加载后通过鉴权路由预热并复测双路 46K 多图请求，核对请求期间的专家回读。清单不会自动预热。
3. GPUStack 路由名和 MaaS 目录键均沿用 `qwen4-35b-a3b-ud-q4-k-xl`。按[原位替换流程](../maas/MODEL-ONBOARDING.md#原位替换与独立新增)用新版本验收文件发布 49,152 上下文，保持对外 ID 与授权。

### Dynamic v3.5 独立对照

[#130](https://github.com/WTaoGitHub/cybercafe-maas/issues/130) · [性能回放](../../tests/deploy/qwen4_video/README.md) · [EgoHome](../../tests/deploy/qwen4_video/egohome_eval/README.md)

沿用上面的 P6 后端和参数。原版 Q4 与 5070 共用文件，保留原路径供原部署使用。新包放在只读 NFS 权重根目录下的独立目录 `qwen4-35b-a3b-ud35-q4-k-xl/`。完整文件名为 `qwen4-35b-a3b-ud35-q4-k-xl.basalt`，本次 38,690,182,786 字节，SHA-256 为 `a559f5a22e9adf6c7a802f24dc038a674340f963d88ecb0ef2a75e8587948a90`。

需要重建时，在 NFS 服务器准备 [Unsloth 1fd6d13 双分片](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF/tree/1fd6d135325831c0cfa7178c95a564cf1eee89bc/UD-Q4_K_XL) 或 [ModelScope 对应文件](https://modelscope.cn/models/unsloth/Qwen4-35B-A3B-GGUF/files?Revision=53b356c7f6f4953974d6f504c0e1da314bce39bd)。预留至少 80 GB 工作空间，使用 [Basalt-Ada v0.11.0-ada.4 源码](https://github.com/KurrynDev13/Basalt-Ada/tree/v0.11.0-ada.4)、Python 3.12 和 NumPy。RAW 为两个分片的目录，BASE 为上文校验通过的原版 Q4 包，OUT 为尚不存在的新文件。均使用绝对路径。以下命令在源码根目录运行。

```sh
set -eu
(cd "$RAW" && sha256sum -c <<'SUMS'
a890a0e126b81d9718d67d35f848c6e92d63d25e34984d4d2d663cedb40fd9ce  Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf
419b93856e79a6f2338160d98d3b6b75042c57786af92c3010405b7b808dc4b4  Qwen4-35B-A3B-UD-Q4_K_XL-00002-of-00002.gguf
SUMS
)
python3 -B tools/convert/convert.py --gguf "$RAW/Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf" \
  --compat-bf16 --sections-from "$BASE" --out "$OUT"
PYTHONPATH=tools python3 -B - "$BASE" "$OUT" <<'PYTHON'
from model_file import ModelFile
import sys
old, new = map(ModelFile, sys.argv[1:])
assert len(new.names()) == 15 and all(new.verify(k) for k in new.names())
for k in ("vision/mmproj", "vision/text_vocab", "dflash2", "tokenizer/vocab.json",
          "tokenizer/merges.txt", "tokenizer/chat_template.jinja"):
    assert new.sections[k][2] == old.sections[k][2], k
PYTHON
sha256sum "$OUT"
```

确认运行账户可读，再按下文预览并应用独立清单。按卡型自动调度，确认新旧路由各自只有同名目标。测试结束若要撤销候选，先停止测试请求，排空后仅通过 GPUStack 缩减候选副本，保留共享后端和原服务。

### Qwen3.5-9B 5070

[两种量化对照 #173](https://github.com/WTaoGitHub/cybercafe-maas/issues/173)使用 GPUStack 2.3.1 和 Qwen3.5-vLLM-custom 0.34.0-r2。按表中链接固定提交，在 NFS 服务端空目录下载完整快照。nyamkhuu FP8 共 13 个文件、12,417,075,440 字节，RedHatAI NVFP4 共 15 个文件、9,384,124,018 字节。逐项核对上游清单、文件大小及 LFS SHA-256 或 Git blob ID，按清单 local_path 的目录名发布到只读共享根目录。两个模型各需一张空闲 5070，按卡型自动调度。

均仅启用文本，关闭思考和前缀缓存，上下文为 2,048 token，使用 Triton 注意力，批预算 512 token。FP8 KV 缓存按每卡固定分配，nyamkhuu 为 459 MiB，RedHatAI NVFP4 为 2,754 MiB。默认 FlashInfer 注意力在 5070 上加载 nyamkhuu 后预热显存不足，见 [#174](https://github.com/WTaoGitHub/cybercafe-maas/issues/174)。每份清单建立同名单目标路由，不加入现役 MaaS 目录。引擎的 max-num-seqs 是调度上限，实际容量还受可用缓存和请求长度限制。部署后应先核对加载路径与 KV 容量，再通过逻辑模型入口做单路和并发验证。

### Qwen3.5-9B-FP8

从 [RedHatAI/Qwen3.5-9B-FP8-dynamic](https://modelscope.cn/models/RedHatAI/Qwen3.5-9B-FP8-dynamic/files?Revision=f6152a52c9db1bf564a704ae2b2c1091b9cddb0b) 固定取提交 `f6152a52c9db1bf564a704ae2b2c1091b9cddb0b` 的完整快照。原部署于 2026-12-08 下载，当时默认分支指向该提交。后续版本更换了分词器和预处理文件，需连同权重一起固定。用空目录暂存 13 个文件（含隐藏文件，共 14,026,883,299 字节），避免残留其他版本的配置。

在 NFS 服务端校验，`STAGING` 指向暂存目录，`SUMS` 指向本仓库的 [SHA-256 清单](qwen3.5-9b-fp8.SHA256SUMS) 绝对路径。

```sh
(cd "$STAGING" && sha256sum --strict --check "$SUMS")
```

全部通过后，在同一文件系统将目录更名发布为 `qwen3.5-9b-fp8-f6152a52`，避免覆盖在用目录。确认 Worker 和推理容器只读可见 `/srv/maas/models/qwen3.5-9b-fp8-f6152a52`。已存在的部署通过 GPUStack 更新来源，保留模型和路由 ID。依次重建旧副本，每次确认新实例的 `local_path`、就绪状态及通过逻辑模型入口的实际推理后再继续。

## 预览、创建、验收

操作机需要 Python 3.9+ 和 PyYAML（本地验证 6.0.3）。只执行已审查的配置。以下命令在仓库根目录用 Bash 或 Zsh 运行。旧 Qwen 专属入口已迁入此目录。

每个自定义后端都要声明 `health_check_path`。GPUStack 2.2.3 对空路径会跳过启动探测。模型环境变量 `GPUSTACK_MODEL_HEALTH_CHECK_PATH` 会覆盖后端设置，显式设置时也必须是以 `/` 开头且不含空白的路径。按引擎选择能反映启动就绪的接口，保留已有的 `/readyz`、`/system_stats` 或 `/v1/models`。旧后端路径为空时，先通过 GPUStack 管理接口更新再预览。上线验收需验证首次真实推理。

```sh
# 离线查看 GPUStack 请求体。更换 config 即可选择另一模型。
python3 -B deploy/gpustack-models/apply.py \
  --config deploy/gpustack-models/models/qwen3.5-9b-fp8.yaml \
  --registry registry.example:5000 --cluster-id 42
```

目标需有 GPUStack v2.2.3 或 v2.3.1 Docker 集群和兼容的 Ready worker。源环境使用 RTX 4080 SUPER 16 GB、驱动 580.95.05、CUDA 13.0。核对每份清单的显存申报和实际主机内存。例如 Phai 在原试点需要至少 26 GiB 可用主机内存。调度申报不保证运行峰值。

- 镜像层和权重文件需独立提供。私仓按 `<REGISTRY>` 后面的路径和不可变摘要准备镜像及全部层，核对 worker 拉取权限和 TLS 信任。MiniCPM 使用固定的公共 GHCR 摘要，可省略 `--registry`。权重来源为 ModelScope 时需要网络或缓存，源部署未锁定仓库提交，严格复现前需核验权重快照。
- 对 `local_path`，目标 worker 和推理容器必须能读取相同路径的文件，核验 [NFS 挂载](../bootstrap/clone/NFS.md)、标记文件及各模型权重清单。复制路径名不会传送文件。若更换目录，同步检查 `backend_parameters` 里的路径和镜像中的搜索路径。
- 管理 API 入口 `GPUSTACK_URL` 为 HTTPS 源地址或回环 HTTP 隧道，不带 /v2。用目标环境的 `GPUSTACK_API_KEY_FILE`（普通文件，权限 600），需要目标集群与部署读权限，应用时还需创建后端、模型和路由的权限。设置 `REGISTRY` 为私仓域名及可选端口、`CLUSTER_ID` 为目标集群数字 ID。

```sh
# 在线只读预览。示例在新集群创建时启动一个原先停用的 OvisOCR3 副本。
cmd=(python3 -B deploy/gpustack-models/apply.py
  --config deploy/gpustack-models/models/ovisocr3.yaml --replicas 1
  --url "$GPUSTACK_URL" --key-file "$GPUSTACK_API_KEY_FILE"
  --registry "$REGISTRY" --cluster-id "$CLUSTER_ID")
"${cmd[@]}"
```

检查目标集群、模型、后端版本、访问策略和副本数。按[模型部署规范](../../AGENTS.md#模型部署)，常规部署由 GPUStack 自动选卡。可用 `worker_selector` 按业务组等标签筛选，禁止通过 `worker-name` 或其他标签绑定具体节点。优先使用 `gpu_selector: null`，也可用 `gpus_per_replica` 指定每个副本的正整数卡数，此时 `gpu_ids` 应省略或留空。MaaS 自动调节只支持单卡副本。清单检查覆盖脚本预览和创建，通过 GPUStack 网页或 API 操作时也需遵守相同规范。

唯一固定设备例外是[原版 FL2VA](models/minimax-h3-fl2va-int4.yaml)，其 Tela 权重仅缓存于目标 worker。先核实缓存，取得用户明确批准，在部署记录中写明原因、目标集群、worker 和 GPU 编号。仅该清单可在预览和创建的命令数组中加 `--gpu-id "$TARGET_GPU"`，格式为 `worker-name:cuda:0`。权重改用共享存储后应撤销例外，恢复自动调度。

```sh
# 在授权发布窗口创建，再按原参数只读查询
"${cmd[@]}" --apply
"${cmd[@]}"
```

`create` 表示计划创建，`created` 表示提交后已回读，`matched` 表示目标配置一致，重复应用不写入。创建通过 `POST /v2/inference-backends` 和 `POST /v2/models` 完成。[原生模型创建接口](https://github.com/gpustack/gpustack/blob/v2.2.3/gpustack/routes/models.py#L633-L722) 同时生成同名路由和指向新模型的单一权重 100 目标。两个 POST 之间没有跨请求事务，中断后先只读预览，可复用匹配的后端。缺版本或同名冲突须先人工核对，脚本不覆盖已有后端。回退时先停流排空，通过 GPUStack 仅撤销本次新增对象，保留共用后端。

- 目标为 0 时，核对无实例。目标为 1 时，等待 `ready_replicas=1`、`target_state=active`。创建成功不代表权重或引擎已就绪。
- 用目标环境授权凭据通过 GPUStack 逻辑入口进行真实调用，匿名请求应被拒绝。Phai 的三条通用代理路由保持 `allowed_principals`，须另行授予新环境身份权限。Tela 使用认证通用代理，验收按对应服务文档执行。文本服务可向 `POST /v1/chat/completions` 发送下列示例，核对 HTTP 200、回答和 usage。重建副本后再次验证。

```json
{"model":"qwen3.5-9b-fp8","messages":[{"role":"user","content":"只回答中国首都的名字。"}],"stream":false,"max_tokens":32,"chat_template_kwargs":{"enable_thinking":false}}
```

## 归档与源环境的差异

- 22 个模型使用 11 份后端配置。Qwen3.5 的两个后端版本均保留。模型明确选择版本。保留启动模板及追加参数的原顺序。原版 RedHatAI 9B FP8 使用 2048 上下文、20 路、3072 token 批预算、1770 MiB FP8 KV 缓存，关闭前缀缓存。
- Qwen4 的两个 Basalt-Ada 路由均为双路，关闭思考和 Prompt Cache。Q4_K_XL 使用 [P6](#4080-super-p6)。IQ4_XS 每路上下文为 33,792，输入分块 5,120，主机内存预留 768 MiB。MaaS [按每个就绪实例两路准入](../../results/responses-20261215/MAAS.md#双路并发验收)。回退引擎到单路前，先把对应模型的 `ready_slots_per_replica` 降为 1 并验证生效。通过 GPUStack 的 Responses 接口执行[原始请求模板测试](../../tests/deploy/qwen4_video/README.md#用原始业务模板复测-responses-接口)。按 #130 补录 Basalt-Ada，按 [#131](https://github.com/WTaoGitHub/cybercafe-maas/issues/131) 停用 Ref2VA Pika 六步并新增独立的 Strata 路由。原版 FL2VA 的副本数仍反映早期归档时的状态，当前测试环境中它保持停用。
- 不迁移数字 ID、私有地址、凭据或运行状态。4B 在源环境指定过一张卡，共享目录版改为自动选择单卡。原版 FL2VA 以占位符代替固定卡。其旧 Model 的 access_policy 为 allowed_principals，实际路由为 authed，创建清单按有效路由设置。
- MiniCPM 源后端为社区 llama.cpp 的 b13043-cuda-custom 版本。新环境用独立的 [llama.cpp-b13043-custom](backends/llama.cpp-b13043-custom.yaml) 保存选中版本的镜像、启动命令和参数格式，避免改写社区后端。以上差异在源集群预览时可能触发冲突保护。
- 6 个已接入 MaaS 的模型带 `maas` 段。应用后返回目录和容量池候选，自动填入目标模型、路由、归属及集群 ID。9B 源目录 revision 名仍含 0.22.1-r1，新环境示例按实际 0.34.0-r2 命名。按[接入手册](../maas/MODEL-ONBOARDING.md#接入步骤)确定发布版本、独立配置授权和计量。原并发为源配置，目标硬件未验收前先按每副本 1 路验证。脚本不写 MaaS。

新增同类模型时，在 `models/` 复制一份同类清单，修改模型名、权重、参数、路由策略及副本数，引用已有后端或新增对应的 `backends/<backend>.yaml`。无 MaaS 接入时删除 `maas` 段。先离线渲染、再只读预览。使用 `python3 -B tests/test_gpustack_deployment.py -v` 做内存回归。当前归档已逐项核对脱敏源配置并模拟两轮应用，新环境下载、初始化、推理和容量仍待实机验收。

## v2.3.1 发布与路由补查

`apply.py --apply` 在新版还需传 `--route-backups "$PRIVATE_DIR"`，指定本环境独占的 0700 目录。预览返回 `configure_route` 时暂不发布。新版在输出 MaaS 候选配置前检查同名、同属、单本地目标，改为权重 0、scoring、least-load、关闭会话亲和及 fail_open。旧版仍校验权重 100。只有完成回读、就绪和调用验证后才向客户开放。

批量处理前确认组织 ID，预览并人工核对有特殊要求的路由。自定义亲和若与系统默认值完全一致，接口无法区分，须用 `--exclude 路由ID` 显式排除，并避免对该路由执行清单应用。多目标、回退、外部提供方、自定义插件等进入 review。工具仅使用 GPUStack 管理 API。

```sh
routes() {
  python3 -B deploy/gpustack-models/reconcile_routes.py --url "$GPUSTACK_URL" \
    --key-file "$GPUSTACK_API_KEY_FILE" --owner "$OWNER_ID" --route-backups "$PRIVATE_DIR" "$@"
}
routes
routes --apply --watch
```

监听进程启动和周期重连时全量核对，期间按路由事件复查。用服务管理器监督进程，检查 review 和退出状态。手工发布前另跑一次预览。更新前重读并备份，API 没有原子比较写入，避免并行编辑。回退先停监听和发布，选取本环境对应 ID 且包含前后状态的备份，执行 `routes --restore "$BACKUP" --apply`。发现配置漂移或只有写前记录时停止，人工比对后再处理。回退后保持监听关闭或排除该路由，避免策略重新生效。

<a id="iq4-xs"></a>
## Qwen4 UD-IQ4_XS 单卡部署

[跟踪 #132](https://github.com/WTaoGitHub/cybercafe-maas/issues/132)。先确认 Compact v3 无在途请求，通过 GPUStack 缩至零副本并等实例退出。保留 Strata 的文件和路由，以及 UD-Q4_K_XL 的独立服务。新模型使用不同后端，旧镜像不需要升级。

- 使用 [Basalt-Ada v0.7.3-ada.5](https://github.com/KurrynDev13/Basalt-Ada/releases/tag/v0.7.3-ada.5) 的 Linux x64 发行包，SHA-256 为 `652a6680997431c723e04b92adf223da6c6fd5e2a84b17902ddae185a9549b95`。沿用旧镜像的 CUDA 13.0 及 Python 依赖层，替换发行包层，解包到 `/opt/basalt`，以 10001:10001 运行。重新构建时核对实际镜像摘要。
- 准备 [Unsloth 两个分片](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF/tree/main/UD-IQ4_XS)。首片 SHA-256 为 `9ac1d6d207656af457571f7acd06896f0af1a71c40cd14ea1c99d2c1d2bd1832`，第二片为 `419b93856e79a6f2338160d98d3b6b75042c57786af92c3010405b7b808dc4b4`。第二片是与 Q4_K_XL 相同的 PLE 查找表。
- 在同版本引擎源码根目录使用 Python 3.12、NumPy，准备可同时容纳输入和输出的工作盘。将 `FIRST` 指向第一片，`BASE` 指向 [#130 的 Q4_K_XL 包](https://github.com/WTaoGitHub/cybercafe-maas/issues/130#issuecomment-7688159277)，`OUT` 指向新的输出文件。转换器使用 IQ4_XS 主模型，复用 BASE 的 BF16 视觉投影和 DFlash2 草稿模型。

```sh
python3 -B tools/convert/convert.py --gguf "$FIRST" --compat-bf16 --sections-from "$BASE" --out "$OUT"
PYTHONPATH=tools python3 -B - "$OUT" <<'PY'
from model_file import ModelFile
import sys
pack = ModelFile(sys.argv[1])
assert len(pack.names()) == 15 and all(pack.verify(name) for name in pack.names())
assert pack.section("experts")[1] == 17448304640
PY
```

本次模型包共 34,110,002,127 字节，SHA-256 为 `7425e08dc02574821b24fc5d593e942fa42e2d0458372dcc6cc8dd7f8d56ce13`。将通过校验的包按清单路径只读提供给 worker。按上文预览并应用 IQ4_XS 清单，已存在的模型通过 GPUStack 排空并缩至零副本，按清单更新参数后恢复单副本。

IQ4_XS 采用 [Q4_K_XL 批量标注推荐配置](../../results/qwen4-video-20261214/ELASTIC-6400-768.md)。同一副本允许两个请求并行，`--vram-elastic --vram-segment-mib 128` 配合双路预分配，减少长输入期间回收专家显存的需要。检查启动日志中两路合计 67,584 个位置及 KV 缓存的实际分配。需要回退到[原单路](../../results/qwen4-video-20261214/IQ4-XS.md)时，在 GPUStack 设回 `--max-running 1 --prefill 4096 --ram-reserve-mib 2048`，移除上述两个显存选项及分段值。
