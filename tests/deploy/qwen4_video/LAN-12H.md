# Qwen4 多图标注局域网 12 小时压测

[#142](https://github.com/WTaoGitHub/cybercafe-maas/issues/142) 验证同一实例能否在两路持续请求下完成整晚的标注。沿用[局域网对照](../../../results/qwen35-public-20261210/REPORT.md)的发压位置。在控制机请求本机 MaaS Chat，MaaS 经 GPUStack 逻辑模型入口调度到内网 worker。SSH 仅用于操作和传输测试包。耗时包含 MaaS、GPUStack 和推理，不覆盖公网或另一台客户机到控制机的网络。

## 开跑条件

- 使用 [Q4_K_XL](../../../deploy/gpustack-models/models/qwen4-35b-a3b-ud-q4-k-xl.yaml) 的现有部署。开跑前检查 GPUStack 只有一个就绪实例、两路并发，MaaS 试点凭据可见该模型。每个实例的 Chat 与 Responses [共享两路](../../../docs/api/MULTIMODAL.md)，须预留测试时段和计量额度。不要另开并行探针。
- 在 GPUStack 记录实例 ID、重启次数、worker 和卡号。通过同一控制面的模型实例、worker 详情每分钟记录重启计数、整机内存和该卡显存已用量，按小时对齐客户端时间。缺样单列，实例替换或重启就分段，不能算同实例长稳通过。客户端只持有推理凭据，资源监测单独进行。
- 先登记本轮目录、发压进程和测试凭据的归属，使用可在 SSH 断开后存活的受控终端。控制机需要 Python 3.10+、支持 Draft 2020-12 的 jsonschema 和可用的回环 MaaS API。按实际部署核对端口，默认值来自 [compose](../../../deploy/maas/control-plane/stacks/maas-core/compose.yaml)。

## 负载与运行

用 [150 窗数据集](README.md#连续测试-150-个不同窗口)的家务与工厂视频。每秒 4 帧，每次请求含目标帧和辅助帧，要求按顺序标注动作、双语描述和证据帧。取原窗口编号 003、009、014、040、044、059、061、070、072、086、104、107、111、119、130，含 9 个完整 60 图窗和 6 个尾窗，一轮 738 图次。按编号循环，重复图像可能命中图像缓存。[150 窗基线](../../../results/qwen4-video-20261214/DUAL-150.md)使用 GPUStack Responses 和不同样本分布，吞吐仅供参考。

已备好 Chat 包时直接从离线检查开始。重建时在仓库根目录使用 Bash、jq、原始 Responses 请求目录 INPUT 和新私有目录 KIT。下面的文件名按原始索引从零起算。将来源说明和许可随包保留，素材和私有结果不进 Git。

```bash
umask 077
mkdir "$KIT" && mkdir "$KIT/input" || exit 1
src=tests/deploy/qwen4_video
cp "$src"/{soak_chat,annotation}.py "$KIT/"
for i in 2 8 13 39 43 58 60 69 71 85 103 106 110 118 129; do
  bash "$src/run_maas_chat_window.sh" --prepare < "$INPUT/$i.json" > "$KIT/input/$i.json" || exit 1
done
```

在控制机进入私有包目录，先执行离线检查。确认 15 窗、738 图次，记录输入摘要。可另在仓库运行 `python3 -B -m pytest -q tests/deploy/qwen4_video/test_soak_chat.py` 验证计时和异常处理。

```sh
python3 -B soak_chat.py input
```

仅在正式测试时段执行下列命令。RUN 指向新目录，交互输入单行 MaaS 推理 Key，也可以从受保护的单行凭据文件重定向标准输入。若只验两笔，将 `--run` 换成 `--smoke`。两种方式都会推理并计量。

```sh
umask 077
python3 -B soak_chat.py input --run "$RUN"
```

- 两笔预热均通过才开始正式计时。两个客户端各自收到结果并校验后立即补下一窗。单调时钟到 43,200 秒停止分发，等待在途请求结束。总用时另含预热和收尾。
- 每次要求返回目标模型、正常结束标记、非空正文、完整用量，并通过 JSON Schema、首段起点、顺序、双语非空和证据检查。此处要求完整用量以便压测对账。结构通过不能证明动作标注正确。
- 首次失败、Ctrl+C 或 SIGTERM 会停止分发，等待在途请求，提前结束时退出非零。无自动重试。MaaS 同步时限 120 秒，客户端套接字超时 135 秒。断流或超时后先查收据，不直接重发。

## 结果与清理

`plan.json` 记录计划。预热和正式结果分别以 `warmup`、`formal` 命名。JSONL 逐条记录请求时间、客户端和服务端请求 ID、窗口号及指标，不写图片、回答或 Key。JSON 汇总中的 `complete` 必须为真，正式阶段应覆盖 12 小时且零失败。比较首末小时和中间各小时吞吐及延迟，再结合 GPUStack 采样判断实例是否稳定。

按发起时间分小时，跨小时请求归入发起小时。P95 为成功请求耗时升序第 ⌈0.95N⌉ 项。首字计到第一段非空正文，整窗计到收到 `[DONE]`。每小时的窗/分钟按该小时发起且最终通过的窗口数计算。全程窗/分钟的分母包含收尾。报告输入输出 token 总量，缺少用量单列失败。

核对发压进程退出。按服务端请求 ID、准入记录及[用量列表](../../../docs/api/README.md#用量列表分页与对账)关联本轮收据，核对预热和正式用量。只清理可确认归属本轮的测试数据，保留未能匹配的记录待查。保留脱敏汇总，删除本轮临时副本和私有日志，复查工作区与控制面。无需修改模型部署。
