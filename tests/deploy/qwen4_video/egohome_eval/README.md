# EgoHome 第一人称视频操作标注对照

[#171](https://github.com/WTaoGitHub/cybercafe-maas/issues/171) · [MaaS 多图接口](../../../../docs/api/MULTIMODAL.md) · [文本接口](../../../../docs/api/TEXT.md)

只测 EgoHome 的单时间轴 Subtasks。在受控客户端通过 MaaS 调用现役模型，每个版本同时最多一笔视频请求，裁判最多四笔。运行会产生计量，输入和回答只保存在私有工作目录。无需更改部署。

## 准备

使用 Python 3.12、jsonschema、FFmpeg。将 [EgoHome 评测代码](https://github.com/perceptron-ai-inc/egohome_public_release/tree/48d05096cdde852662a019c4c1b2b09b56076ad1) 的仓库根目录设为 PYTHONPATH。使用 [EgoHome 数据集](https://huggingface.co/datasets/PerceptronAI/EgoHome/tree/9389a47fb86e04d2c4f00e11dab57f45fce37fa1) 的 data/test 目录，内含 metadata.jsonl 和 137 个 MP4。遵循[数据许可和评测授权](https://github.com/perceptron-ai-inc/egohome_public_release#license)。原始视频、标签、私有请求、密钥和响应均不提交。

在仓库根目录设置 T、TMPDIR 和 PYTHONPATH。TMPDIR 指向本次独立的私有目录。先运行离线检查，无需模型和视频。

```sh
T=tests/deploy/qwen4_video/egohome_eval
python3 -B "$T/verify.py"
```

## 执行

设置 MAAS_BASE_URL 为可信 MaaS 根地址（不含 /maas/v1），MAAS_API_KEY 需有三款模型的调用权限。OUT 必须为新目录。只检查裁判时使用第一条命令。完整评测使用第二条，会先在本次运行中检查裁判。DATA 指向上述 data/test，TEMPLATE 使用[已有 150 窗私有输入](../README.md#连续测试-150-个不同窗口)的 input/0.json，FFMPEG 指向 FFmpeg 可执行文件。

```sh
python3 -B "$T/benchmark.py" "$OUT"
python3 -B "$T/benchmark.py" "$OUT" --data "$DATA" --template "$TEMPLATE" --ffmpeg "$FFMPEG"
```

[pairs.tsv](pairs.tsv) 每行依次为类别、参考动作、应匹配描述、应排除描述。按 EgoHome 规则构造，允许同一操作更换物品或表面。两轮各 100 对打乱后独立请求，偶数编号应匹配，奇数编号应排除。每轮至少 95 对正确，两轮至少 99 对判定一致，反向动作不能误放。该检查没有独立人工标注的真实业务输出，不能推算真实裁判准确率。

按 4 FPS、768 × 504、每窗最多 48 个目标帧和前后各 6 个辅助帧构造请求。图片编号使用 60 FPS 逻辑时间轴，间隔 15。保留完整视频尾部。以每段 start_image 到下一起点或本窗末尾为区间，使用 description_en。将各窗区间按原时间轴拼接，不自动合并跨窗操作。格式、顺序、双语或证据非空检查失败时，该版本该片段计零。请求失败或回答截断时中止。裁判格式异常时最多再判三次，优先用完整 JSON 的布尔值。若四次解释都损坏，仅当四次首字段均为唯一且一致的 match 布尔值时保留判定并发出提示。其余缺失或冲突中止，不计为不匹配。

calibration.json 保存预检结果，各窗 JSON 保存回答和用量，votes.jsonl 按参考文本和预测文本去重保存判定。scores.jsonl 每行一个视频片段。主指标对各片段 psd 取算术平均，直接使用官方 permissible_subsegment_dice。额外统计时间交并比至少 0.75 的一对一匹配数 boundaries，其中语义也相符的计入 both。分别将两倍的匹配总数除以人工段数 gold 与预测段数 predicted 之和得到两种 F1。窗口切点也计入分段，严格分段分数会受切窗影响。业务提示词和裁判与官方榜单不同，只在本次同条件下比较。

## 分段 F1 归因复测

分段分析使用同一版数据、评测代码和依赖。DATA 为 data/test，CLIPS 为上次交付的 [clips.csv](../../../../results/egohome-20261231/clips.csv)。在仓库根目录设置上文的 T、PYTHONPATH 和 TMPDIR。

只需要原始 metadata.jsonl 和逐片段统计就能离线重现时间取整、切窗、空白段和段数上限实验。上限计算在每个窗口内枚举上一段的起点，保留每种段数能命中的最多人工段。因为两条时间轴各自不重叠，交并比超过一半时不可能重复命中同一段。

```sh
CLIPS=results/egohome-20261231/clips.csv
python3 -B "$T/boundary_reference.py" "$DATA/metadata.jsonl" "$CLIPS"
```

有保存在私有目录 PROBE 中的对照回答时，离线重算九组分数，CSV 指向新文件。无需语义裁判。按时间顺序做一对一匹配，在每个阈值最大化命中数。含不合法区间的片段在相应条件下计零。

```sh
python3 -B "$T/boundary_probe.py" "$PROBE" "$DATA/metadata.jsonl" --csv "$CSV"
```

下面的完整对照会调用两版模型合计 352 次，按现役服务计量。只在已授权测试客户端运行，使用上述环境变量、原始模板和全新 PROBE 目录，先确认评测时段和容量。按源视频抽取 16 个片段，各取前 12 秒及后文。F、G、I 会提供参考段数或标签，仅用于定位问题。实际运行的 A–F 和 G–I 分两批发送，脚本合并两批。完成后按项目规则清理输入和原始输出。

```sh
python3 -B "$T/boundary_probe.py" "$PROBE" "$DATA/metadata.jsonl" --run \
  --clips "$CLIPS" --template "$TEMPLATE" --ffmpeg "$FFMPEG" --csv "$CSV"
```

追加的 A/H 对照取同一批视频的第 12 到 24 秒，前后各 1.5 秒仅供理解。离线与在线命令都加 `--offset 12`，并改用独立的 PROBE 目录和 CSV 路径。在线复测仅发出该窗口的 64 次请求。两组按源视频交替先后次序。

合并评分时在首窗离线命令中加 `--follow-up "$NEXT"`，NEXT 指向追加对照的私有回答目录。按 24 秒整段重新匹配，保留模型的 12 秒切点，人工参考不在中间切开。此模式不发起请求。

## 两项 P0 的全量配对实验

使用上文的依赖、环境变量、原始模板和私有目录。先执行两轮裁判预检，再按片段 ID 倒序抽帧。每窗每版分别运行原始请求和逐图编号请求，按片段序号与窗序号之和的奇偶交替先后。编号严格取自当前图片元数据，包括前后辅助帧。其余参数、图片与约束不变。

```sh
python3 -B "$T/paired.py" "$OUT" --data "$DATA" --template "$TEMPLATE" --ffmpeg "$FFMPEG"
```

使用独立空目录。中断后可在同一目录以相同参数重试。重做预检，只跳过两版已完成、模型和请求摘要均相同的窗口。每个窗口和条件仅在两版均返回后落盘，未落盘的请求重试会再次计量。全量共 704 窗 × 2 种请求 × 2 个版本，视频推理 2,816 次。

### 跨窗衔接与评分

在同一私有目录中对两种请求分别计算原始、合并两组，四组共用同一份裁判判定。CSV 和 REPLAY 为两个新文件。

```sh
python3 -B "$T/compare.py" "$OUT" "$DATA/metadata.jsonl" "$CSV"
python3 -B "$T/compare.py" "$OUT" "$DATA/metadata.jsonl" "$REPLAY" --offline
cmp "$CSV" "$REPLAY"
```

每版每片段先校验完整性，结构失败沿用整片计零。只比较相邻窗口的尾段和首段，输入为原始英文动作描述。Qwen3.5-9B 用独立的连续性提示判断是否同一次持续操作，看不到参考标签、模型名、实验组或评分。目标、物品、方向或操作阶段不同、重复取放或信息不足时要求保留切点。它只看文本，可能误合并。只接受明确的 YES 或 NO，格式错误重试两次，最终无法解析则中止。

连续合并多窗时按原始相邻对决定去留。合并后的区间取并集，描述取持续时间最长的原段，时长相同取最早一段。只构造评测所需的时间和英文描述，保留原始回答。随后按新时间区间重新生成与人工标签重叠的文本对，补齐新判定。links.jsonl 保存衔接判定，votes.jsonl 单独缓存评分判定。中断重试使用新的 CSV 文件名。只在同轮实验内复用缓存，调整模型或提示后须使用独立目录。

CSV 每个片段 8 行，model 为 q4 或 nv，variant 为 base 或 tag，merged 为 0 或 1。合并组的 candidates 和 removed 是可比较与实际删除的切点数。input_tokens 和 output_tokens 为该份视频回答用量，在合并前后重复展示，汇总费用时只计一次。评分与原始 benchmark.py 共用相同函数，聚合方式见上文。

```sh
python3 -B "$T/summarize.py" "$CSV"
```

汇总入口只接受上述固定版本的完整测试集。核对八组覆盖、失败标记、合并段数和推理用量。依次输出严格分段 F1、联合 F1 和 PSD 的百分制分数与配对差值。以源视频为单位有放回抽样 10,000 轮，各组每轮使用相同源视频清单，重算总体指标，取第 250 和第 9,750 个差值。interaction 为叠加组减去两个单项组再加原始组，反映一个优化是否改变另一个优化的收益。

### 两版 Q4 的 GPUStack 质量对照

沿用上面的官方数据、评测代码、原始模板和裁判预检。在控制面使用本机 GPUStack 回环入口，端口 18080。GPUSTACK_KEY_FILE 指向仅允许现役 Q4、独立 UD35 和 `qwen3.5-9b-fp8` 推理的临时密钥。两端共用视频输入，单路并行发送。该模式不使用 MaaS 客户密钥。

```sh
T=tests/deploy/qwen4_video/egohome_eval
python3 -B "$T/benchmark.py" "$OUT" --gpustack-ud35 --data "$DATA" --template "$TEMPLATE" --ffmpeg "$FFMPEG"
```

首次使用空目录，保留原始切窗且不插入逐图编号。中断后只在模型、数据、提示词和裁判均未变时用原命令续跑。程序复核模型名、请求摘要和帧范围，复用两版均已落盘的窗口和有效判定。每次重新预检，完成全部评分后生成 scores.jsonl。检查 137 个片段、704 窗及两版输入量。原始视频、回答、判定和密钥须留在私有目录，复核完成后清理。

评测完成后，使用同一版本的官方依赖和私有目录复算每个片段。导出只包含片段编号、计数和得分的 CSV，要求目标文件尚不存在。第二条命令只依赖 Python 3.12 标准库，可以单独对已发布的 CSV 做复核。按 46 部源视频成对重采样，输出候选减现役的严格分段 F1、联合 F1 和 PSD 差及 95% 区间。

```sh
python3 -B "$T/ud35_summary.py" "$CSV" --run "$OUT" --metadata "$DATA/metadata.jsonl"
python3 -B "$T/ud35_summary.py" "$CSV"
```
