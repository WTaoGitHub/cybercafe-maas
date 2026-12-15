# 在 GPUStack 上部署 Qwen4 Compact v3

[模型清单](../models/qwen4-35b-a3b-compact-v3-strata.yaml)复用 [Strata 后端](../backends/strata-qwen4-custom.yaml)。2026-12-15 以独立鉴权路由 `qwen4-35b-a3b-compact-v3-strata` 接替旧 Strata 单副本。GPUStack 自动选卡，原 Basalt-Ada 与 Strata UD 的文件独立保留。跟踪见 [#131](https://github.com/WTaoGitHub/cybercafe-maas/issues/131)。

## 准备输入文件

从 [Strata 官方模型仓库](https://modelscope.cn/models/strata-engine/Qwen4-35B-A3B-Strata/files?Revision=8014efb170c7a986101e11add614d17d8fc28ac2) 的固定版本下载下列文件，保留 `tokenizer/` 子目录。主文件大小为 15,262,613,504 字节，文件名必须带 `-v3`。另复制一份[已有的 DFlash2 草稿包](README.md#准备文件)到同一目录。草稿模型提前预测候选 token，由主模型统一验证。

使用与部署镜像一致的 Linux x86_64 控制包 0.1.79。为转换进程提供足够主机内存和磁盘空间。下列命令在离线转换环境运行。将输入目录挂载在 `D`，把 [compact-v3.json](compact-v3.json) 的绝对路径设为 `CONFIG`。如果更改挂载路径，需同步修改清单与配置并重新转换，因为 [GGUF 会记录原始专家文件的绝对路径](https://github.com/Niko1221/Strata/blob/v0.2.30/terminal/tools/qwen4_strata_to_gguf.py#L83)。

```sh
set -eu
D=/srv/maas/models/qwen4-35b-a3b-compact-v3-strata
cd "$D"
sha256sum -c <<'SUMS'
8719b8a8062958b26345759020c6f72317ef1a1acd83df2387ca032cf226cbf7  Qwen4-35B-A3B-Compact-v3.strata
2d98fe1c307fa80497dfc5e10ac47afddee0154a210f420431fe51831cda2c60  Qwen4-35B-A3B-PLE-Q4.gguf
950cf1924f70cc7022d77a8608e2530441c877c4668095571392ded39f2005b0  Qwen4-35B-A3B-Vision.strata
33d8fe1cbc49b3320af4afe54b00b9cb14dbf26745e2284fa601bbf46eb958e0  tokenizer/chat_template.jinja
fd7aeda4b1c5c23c80381ab32a06bde66a1da9a0266a3ae75eff7395c83a09fc  tokenizer/generation_config.json
acfb8b5f1aefe5b6705cb33f4bd82e0525efcd6c26658f26a15397696983262e  tokenizer/tokenizer.json
316eca8075beddb07a7b31357de252d0a208b9e550d44ec723459e46c8dafda9  tokenizer/tokenizer_config.json
5998c27230a728413d0011a3f9522ea9f856b1ccd8d7f078c4a3335b62ff008b  df2.pack
SUMS
cd /opt/control
python/bin/python3 -B - "$D" <<'PY'
from pathlib import Path
import setup
from strata_control import qwen4_family as q
import sys
m = Path(sys.argv[1])
paths = q.main_paths(m, "Compact")
tok = {name: m / "tokenizer" / name for name in q.TOKENIZER_FILES}
result = setup.qwen4_main_prepare(
    paths, m / "Qwen4-35B-A3B-Compact-v3.strata",
    m / "Qwen4-35B-A3B-PLE-Q4.gguf", tok,
    vision_strata=m / "Qwen4-35B-A3B-Vision.strata", build="Compact",
)
print(result)
assert result["ok"] and result["vision_ok"]
assert (paths["pack"] / "tokenizer/vocab.json").is_file()
assert (paths["pack"] / ".strata-q4s-pack-fixed").is_file()
assert paths["profile"].stat().st_size == 81944
PY
cp "$CONFIG" "$D/run.json"
```

[上游准备函数](https://github.com/Niko1221/Strata/blob/v0.2.30/terminal/setup.py#L12992-L13067)生成主干文件、专家索引、专家访问顺序和视觉投影。原始 v3 文件保存按输入选用的专家子网络权重，运行期间需要持续可读。实机文件集约 34.26 GB，转换期间另需临时空间。确保运行用户 10001 能遍历目录并读取全部文件。

## 运行与回退

[IQ4_XS 对照](../README.md#iq4-xs)开始后，本清单默认零副本。需要恢复时，先确认有空闲卡，在 GPUStack 将现有模型调到 1 个副本。全新环境首次创建时用 `--replicas 1`。

鉴权由 GPUStack 逻辑路由执行。Strata 自身未配置独立密钥，部署网络需限制对引擎端口的访问。

1. 使用[通用部署入口](../README.md#预览创建验收)预览，确认单路、`authed`、目标集群和已存在的后端。卡位不足时，先确认旧 Strata 请求已结束，通过 GPUStack 将其缩至零并等待旧实例退出，再应用新清单。路由名已变化，调用方指定新模型名。
2. 要求目标状态为 `active`，就绪副本 1，匿名请求被拒绝。通过 GPUStack 验收短文本和 50 帧标注。确认输入图像实际计入、DFlash2 采纳数非零、没有思考和提示复用。仅文本响应成功无法证明视觉模块可用。
3. 回退时通过 GPUStack 排空 Compact 并缩至零，再恢复旧 Strata 的单副本和原路由名。不要删除共享后端。

[运行配置](compact-v3.json)使用主引擎 `strata`。上下文上限 33,792，输入分块 4,096，INT8 KV 按需增长。KV 缓存保存已处理 token 的中间状态以免重复计算。无盘环境中将约 10.7 GiB 的 PLE 查找表设为 `ram`，以减少按 token 组合查向量时的远端读取。该参数只请求锁页，实际锁定情况取决于容器限制。草稿窗口采用[主引擎推荐值](https://github.com/Niko1221/Strata/blob/v0.2.30/terminal/strata_control/drafting.py#L1123-L1134) 6，置信阈值 0.35。
