# Qwen3.5-9B 单副本工单对照

[速度与并发](measure.py)使用固定生成长度，适合计时。[准确率](accuracy.py)允许自然结束，按每张工单的标准答案评分。三个部署的逻辑模型名见 `accuracy.py` 中的 `ROUTES`。

## 准确率复测

使用 Python 3.12、httpx 0.28。先在 GPUStack 核实三条路由各有一个就绪目标、实际显卡和权重符合预期，确认有空余容量。通过控制面回环地址调用，使用有三条路由推理权限的密钥文件。在当前目录执行，输出文件须不存在。

```sh
python3 -B test_tickets.py
python3 -B accuracy.py --suite copy --key-file "$KEY_FILE" --output "$PRIVATE_DIR/copy.jsonl"
python3 -B accuracy.py --suite zh --key-file "$KEY_FILE" --output "$PRIVATE_DIR/zh.jsonl"
python3 -B accuracy.py --suite zh --lanes 1 --key-file "$KEY_FILE" --output "$PRIVATE_DIR/solo.jsonl"
```

- copy 复用 [round32](../../maas/benchmark_public_chat.py) 的 32 张合成设备巡检工单，每张只测一次。zh 由 [tickets.py](tickets.py) 固定种子生成 200 道中文题，第一道沿用[项目计算样例](../../maas/fixtures/qwen35_chat/request.json)的用户消息。测试程序重新解析工单文本，独立复算标准答案。
- 主测对每个模型每批发两道相同的题，所有响应完成后再发下一批。用单路逐题复测中文组，单独报告。请求温度为 0、关闭思考、非流式、上限 256 token，无输出下限。
- 输出为每个模型每题一行，含题号、回答、用量、结束原因和状态。对照时以 case 和 route 联合匹配，每个组合应恰有一行。只把 status 为 correct 的行计为正确，按组内题数计算比例。响应需正常停止、无额外思考内容，正文合并连续空白并去除首尾空白后与答案完全相同。遇到服务错误立即停发，避免将不完整的题集用于对照。
