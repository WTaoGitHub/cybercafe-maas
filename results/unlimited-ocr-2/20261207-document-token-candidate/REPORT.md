# Unlimited-OCR-2 文档级统一用量候选验收

2026-12-07，北京时间。以同一份 18 笔固定矩阵，经 GPUStack v2.2.3 的临时私有逻辑模型路由完成两轮真实推理。最终轮使用严格的引擎内部核对。MaaS 正式收据继续报告成功页数，`tokens.status=unavailable`。 [Issue #11](https://github.com/WTaoGitHub/cybercafe-maas/issues/11)

## 候选口径

SGLang 只在整份文档成功、页数完整、用量核验通过时返回 `usage.document_tokens`。对象内的 `input_tokens` 使用现有逻辑输入算法，把原始页和模板文本各计一次。窗口复用和上下文重算会改变执行量，均不重复计入这个输入数。

`output_tokens` 来自调度器的终止计数，记录实际生成至停止位置的 token。调度器报告的计数和传给 API 层的 token ID 列表均已剔除复用窗口复制的旧 token。两者长度必须严格相等。结果拼接可能丢掉重叠页或多余内容，须在拼接前统计生成量。未拆窗时将终止记录与响应的输出计数核对。进入拆窗编排后，SGLang 逐窗核对终止记录、顺序及每页交付归属，并确认各窗计数之和等于整份输出。核对在引擎内部完成，MaaS 只需消费这一对任务级字段。

候选保留原生 `prompt_tokens`、`completion_tokens` 和 `total_tokens` 的口径，以及原有窗口诊断。任何一路证据缺失、不一致、生成被截断或页面不完整时省略整对用量。候选覆盖标准非流式、`n=1`、固定 `crop_mode=true` 和行内 RGB PNG 文档请求。 [构建层](../../../deploy/unlimited-ocr-2/Dockerfile.logical-usage) · [候选补丁](../../../deploy/unlimited-ocr-2/patch_logical_usage.py) · [CPU 自检](../../../deploy/unlimited-ocr-2/test_logical_usage.py)

## 复跑办法

用相同 PDF 渲染和模型修订重建 16 份请求，另原样重发其中两份。按上一轮固定的 `pypdfium2` 和 tokenizer 生成离线参照。把 GPUStack 私有候选路由配妥并确认 SGLang 就绪后，用已授权的短期 Key 运行验收器。此工具为验收另外核对引擎的逐窗诊断和 OCR 页标记。后续 MaaS 接入该用量时读成对字段即可。

```sh
python3 tests/maas/fixtures/make_document_token_probe.py --model "$GPUSTACK_MODEL" "$PRIVATE_DIR/matrix"
python3 tests/maas/fixtures/count_unlimited_ocr_input.py --tokenizer "$TOKENIZER" \
  "$PRIVATE_DIR"/matrix/scale-*.json "$PRIVATE_DIR"/matrix/mix-a3-*.json \
  "$PRIVATE_DIR"/matrix/contrast-small-*.json > "$PRIVATE_DIR/reference.jsonl"
python3 tests/maas/fixtures/verify_document_logical_usage.py --document-tokens \
  --model "$GPUSTACK_MODEL" --manifest "$PRIVATE_DIR/matrix/manifest.json" \
  --reference "$PRIVATE_DIR/reference.jsonl" "$PRIVATE_DIR/run"
```

`GPUSTACK_BASE_URL` 和 `GPUSTACK_API_KEY` 由私有环境传入。验收器串行发送，每笔只发送一次。原始请求和回复留在私有目录。 [样本生成](../../../tests/maas/fixtures/make_document_token_probe.py) · [离线计数](../../../tests/maas/fixtures/count_unlimited_ocr_input.py) · [GPUStack 验收器](../../../tests/maas/fixtures/verify_document_logical_usage.py) · [上轮输入验证](../20261207-logical-input-candidate/REPORT.md)

## 本地校验

原始 wheel 和带非流式限制的实际父镜像源码都通过 CPU 自检。覆盖未拆窗、单窗拆分和多窗，以及终止计数不一致、窗口不完整、页数不符、生成中止和分词异常时省略新字段。镜像构建内的自检通过，MaaS 文档适配器与收据的 42 项现有回归测试通过。

## GPUStack 实测

最终轮北京时间 11:36:24.631–11:37:33.678，18 笔各提交一次且全部 HTTP 200。87 页的标记和顺序均正确，实际 1–4 窗。任务输入合计 77,478，与独立参照逐笔相等。任务输出合计 3,955，18 笔均等于引擎原生输出。单页走未拆窗路径，2–3 页样本也覆盖了进入拆窗编排但实际只有一窗的情况。另外 15 笔覆盖 2–4 窗。两笔原样重发的请求摘要、输入、输出与窗数均一致。旧实验平铺字段 18 笔均已省略，旧三项用量与上轮同名样本逐笔一致。 [逐笔记录](measurement.json)

| 样本 | 页数 | 实际窗口 | 离线输入 | 任务输入 | 输入差值 | 旧 prompt_tokens | 任务输出 | 核对用窗口输出 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `scale-01-150` | 1 | 1 | 909 | 909 | 0 | 909 | 42 | 调度器终止计数 |
| `scale-02-150` | 2 | 1 | 1813 | 1813 | 0 | 1813 | 90 | 90 |
| `scale-03-150` | 3 | 1 | 2717 | 2717 | 0 | 2717 | 135 | 135 |
| `scale-04-150` | 4 | 2 | 3621 | 3621 | 0 | 4679 | 185 | 138 + 47 |
| `scale-05-150` | 5 | 2 | 4525 | 4525 | 0 | 5583 | 230 | 138 + 92 |
| `scale-06-150` | 6 | 2 | 5429 | 5429 | 0 | 6487 | 275 | 138 + 137 |
| `scale-07-150` | 7 | 3 | 6333 | 6333 | 0 | 8442 | 322 | 138 + 137 + 47 |
| `scale-08-150` | 8 | 3 | 7237 | 7237 | 0 | 9346 | 367 | 138 + 137 + 92 |
| `scale-09-150` | 9 | 3 | 8141 | 8141 | 0 | 10250 | 412 | 138 + 137 + 137 |
| `scale-10-150` | 10 | 4 | 9045 | 9045 | 0 | 12198 | 459 | 138 + 137 + 137 + 47 |
| `mix-a3-before-150` | 4 | 2 | 3621 | 3621 | 0 | 4679 | 176 | 133 + 43 |
| `mix-a3-before-200` | 4 | 2 | 3621 | 3621 | 0 | 4679 | 176 | 133 + 43 |
| `mix-a3-after-150` | 4 | 2 | 3621 | 3621 | 0 | 4679 | 179 | 136 + 43 |
| `mix-a3-after-200` | 4 | 2 | 3621 | 3621 | 0 | 4679 | 179 | 136 + 43 |
| `scale-04-150-repeat` | 4 | 2 | 3621 | 3621 | 0 | 4679 | 185 | 138 + 47 |
| `mix-a3-after-200-repeat` | 4 | 2 | 3621 | 3621 | 0 | 4679 | 179 | 136 + 43 |
| `contrast-small-before-150` | 4 | 2 | 2991 | 2991 | 0 | 4027 | 182 | 136 + 46 |
| `contrast-small-after-150` | 4 | 2 | 2991 | 2991 | 0 | 3419 | 182 | 136 + 46 |


每轮另发一笔单页 `max_tokens=1` 负对照。GPUStack 返回 HTTP 200，`finish_reason=length`，保留旧用量 909／1／910，并省略 `usage.document_tokens`。先导轮和最终轮各自都通过了这项检查。

## 恢复和清理

两轮各自恢复了原模型 2/2，原路由及访问策略均通过核对，副本调节器恢复 Apply、未暂停且无未决写入。GPUStack 两个原实例的 SGLang 就绪日志与本实例监听端口一致。临时模型、路由、后端、用户、Key、用量汇总、明细和归档均已核验为零。临时 SSH 隧道、控制机的候选及父镜像引用和构建资源均已核验清除。两轮临时 registry 标签均返回 404，仅删除本轮新增且没有其他仓库引用的对象。GPUStack 原生接口确认测试实例已退出。worker 本地镜像缓存未独立核验。
