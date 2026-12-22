# 三模型实机验收样本

PP 的同步、异步入口和 Ovis 的异步入口共用[固定图片](../../ovisocr3/fixtures/service-report.png)。核对标题、报告编号 `QSR-2026-0410`、数量 `128`、时长 `12 minutes`、状态 `Complete` 及阅读顺序。每个成功请求的图像用量应为 1。

[固定 PDF](ocr-service-verification.pdf) 包含两张合成页面。每页标题是 `Service Verification`。第一页内容为 `ALPHA Report` 和 `Reference 2048`，第二页为 `BRAVO Report` 和 `Reference 4096`。

在仓库根目录运行 `python3 -c "import hashlib, pathlib; print(hashlib.sha256(pathlib.Path('tests/maas/fixtures/ocr-service-verification.pdf').read_bytes()).hexdigest())"`，期望值为 `00e2ea4a71ef5fe1219d7589844507291fa5a22ad7672bd0f22ae7b64485b14c`。实机验收需要运行中的 MaaS 测试入口、已授权的测试项目以及就绪的 GPUStack 模型。按[文档任务调用步骤](../../../deploy/maas/DOCUMENT-OCR.md)上传 PDF 并提交 Unlimited 异步任务，从结果文件逐页核对文字与顺序，确认成功页数为 2、成功计量事件只有一条。

下载该任务的结果文件和 `GET /maas/v1/tasks/{id}/usage` 返回的完整收据后，可用 Python 3 校验样本文字、顺序、计量单位、数量及两处收据 ID。每次冷启动和重建分别保存一对响应，传入实际模型名。计量事件唯一性另按同一任务 ID 在测试库核对。

```sh
python3 tests/maas/fixtures/verify_ocr_result.py document.unlimited-ocr-2 result.json receipt.json
```

## E9 仓库补充包

使用[离线恢复工具](../../../scripts/maas/restore_offline.py)和原密钥。按[运维手册](../../../docs/handbooks/OPERATIONS.md#8-备份异机保管与恢复)准备私有目录 `PRIVATE_DIR`，将 `BUNDLE` 设为受控的仓库补充包目录。仓库补充包的回执只提供密文校验，须在解密后执行第二步，核对所有随包对象的摘要、大小、清单引用和标签归属。两步均在仓库根目录执行。

```sh
.venv-maas/bin/python -m scripts.maas.restore_offline --control \
  "$BUNDLE/supplement.tar.enc" "$BUNDLE/receipt.json" \
  "$PRIVATE_DIR/supplement.tar" --key .maas/backup.key &&
.venv-maas/bin/python tests/maas/fixtures/verify_registry_supplement.py "$PRIVATE_DIR/supplement.tar"
```

按[仓库恢复记录](../../../results/maas-control-plane-baseline-20261203/CONTROL-STATE-RESTORE.md)另行核验包外缓存对象。完成后清除本次恢复的明文。

## Qwen4 同步长输出

[verify_long_output.py](verify_long_output.py) 需要 Python、httpx、已授权的测试凭据和独立的 MaaS 测试项目。设置 `MAAS_BASE_URL` 为不含路径的入口根地址，`INFERENCE_KEY_FILE` 为只读凭据文件。脚本每次调用一次真实推理，默认申请 8,192 个输出 token，可用 `--tokens` 指定正整数。脚本只输出时长、终态和用量统计。确认测试容量可用后运行。

```bash
python -B tests/maas/fixtures/verify_long_output.py chat/completions --stream --tokens 16384 --towns --temperature 0.8 --setting "a volcanic valley"
python -B tests/maas/fixtures/verify_long_output.py responses
python -B tests/maas/fixtures/verify_long_output.py chat/completions --long-input
python -B tests/maas/fixtures/verify_long_output.py responses --stream --long-input
```

`--towns` 生成虚构城镇记录，适合复测长输出。`--long-input` 增加 23,000 个合成英文词，`--setting` 改变故事场景和输入样本。并行跑两笔需要两个可用名额。模型可能自然结束。以 `tokens` 和收据核对实际输出，流式 `chunks` 只表示非空文本分片数。Chat 的 `length` 和 Responses 的 `max_output_tokens` 表示达到长度限制。异常或没有终态时先查收据和活动状态，不自动重发。

### KC 客户入口长输出计时

[verify_kc_timeout.py](verify_kc_timeout.py) 需要 Python、httpx 和有权使用 Qwen4 的测试账户。将 `KC_BASE_URL` 设为已确认的 HTTPS 客户入口根地址，不含 `/v1`，`KC_KEY_FILE` 指向该入口的只读测试密钥文件。每次只发一笔真实请求，可能产生费用。确认名额可用后逐笔执行。

```bash
python -B tests/maas/fixtures/verify_kc_timeout.py chat/completions --stream --tokens 21504 --setting "a mountain village"
python -B tests/maas/fixtures/verify_kc_timeout.py responses --tokens 13312 --setting "an isolated coastal plateau"
```

加减 `--stream` 切换模式。连接等待 10 秒，读取等待 390 秒。输出请求 ID、HTTP 状态、首末正文时间、最大正文间隔及协议终态，不打印正文。流式收到 HTTP 200 后仍可能返回错误事件。非零退出时先按请求 ID 和时间核查各层终态与用量，不自动重发。不同入口的结果需分别记录。

### 在隔离实例复测旧时限

[delay_sync_delivery.py](delay_sync_delivery.py) 使用普通 MaaS 测试环境变量和同一版能力快照，需要独立数据库，库名以 `_test` 结尾。只在独立测试实例中用以下命令代替 API 启动命令，将测试 Nginx 指向该回环端口。禁止接入现役服务。

```bash
PYTHONPATH=. python -B tests/maas/fixtures/delay_sync_delivery.py --port "$TEST_API_PORT"
```

测试程序通过 HTTPX 的响应钩子在 MaaS 读取真实 GPUStack 响应时暂停一次。流式从收到响应头 50 秒后的下一个数据块开始暂停 80 秒，非流式从首个数据块开始暂停，默认 130 秒，可用 `--nonstream-delay` 调整。只有实际总时长越过旧时限，才能判定覆盖了该边界。暂停期间引擎可能继续计算，墙钟时间不能直接用来推算生成速度。复测完成后停止隔离实例，清理独立数据库和临时配置。
