# PDF URL 90 MiB 与 10 秒下载时限生产验收

2026-12-16（北京时间） · [Issue #102](https://github.com/WTaoGitHub/cybercafe-maas/issues/102) · [发布源码](https://github.com/WTaoGitHub/cybercafe-maas/commit/2bb60cc9613a8230657c6b52e8d075605fa003a2) · [客户契约](../../../docs/api/openapi.yaml)

**生产已开放。** Unlimited-OCR-2 的 `document_url` 可接收最大 94,371,840 字节的 PDF。MaaS 在受理前下载到内存，下载总时限仍为 10 秒。图片和内嵌 Base64 默认仍为 10 MiB。下载超时或超限时没有任务 ID。生产 GPUStack 中三款 OCR 保持原有停用状态，验收截至任务受理、文件回读和取消，未做 OCR 推理。

## 客户入口与真实公网源

通过独立校验容器从获准业务网桥访问现役客户代理，使用同一授权身份提交任务。下表计时包括客户入口、鉴权和响应开销，每行是一笔请求。

| 输入 | HTTP 结果 | 耗时 |
|---|---|---:|
| [iText 单页样本](https://github.com/itext/itext-java/blob/3043618466709a060607654a2b3237db76d30836/kernel/src/test/resources/com/itextpdf/kernel/pdf/PdfFontCacheTest/DocumentWithType0Noto.pdf)，16,024,621 字节 | 202，超出旧 10 MiB 上限的文件受理成功 | 2.564 秒 |
| 原键原请求重提 | 200，复用原任务 ID | 0.041 秒 |
| [TrueFileSize 的 100 MiB PDF](https://cdn.truefilesize.com/pdf/sample-100mb.pdf)，声明长度 104,857,600 字节 | 413，`INPUT_SIZE` | 0.820 秒 |
| [HTTPBingo 持续分块响应](https://httpbingo.org/drip?duration=10&delay=0&numbytes=100)，仅测下载总时限 | 408，`IMAGE_FETCH_TIMEOUT` | 10.035 秒 |

生产主机连接 GitHub 原始文件域名失败，改用 [jsDelivr 固定提交镜像](https://gcore.jsdelivr.net/gh/itext/itext-java@3043618466709a060607654a2b3237db76d30836/kernel/src/test/resources/com/itextpdf/kernel/pdf/PdfFontCacheTest/DocumentWithType0Noto.pdf)。GitHub 原件、生产主机取得的镜像及经客户入口回读的文件 SHA-256 均为 `89e97b7873ba0777d472b09881ff2bdf986983f5617fb925b91532706057e1f9`。另两次源站返回 400 和 404 的探测均收到 422，未计入超时或大小边界。

## 精确字节边界

未取得可直连且精确到指定字节的公网 PDF。另在**现役 API 容器的独立进程**中加载同一应用和配置，用 HTTPX 测试传输提供合成单页 PDF，保留实际鉴权、下载循环、PDF 校验、生产任务库和文件卷。未改动在服进程、客户代理或公网访问策略。下表不包含公网传输和客户代理耗时。

| 分块输入 | 结果 | 耗时 |
|---|---|---:|
| 94,371,840 字节 | 202，原始字节数、数据库摘要、落盘文件摘要一致 | 0.551 秒 |
| 94,371,841 字节 | 413，`INPUT_SIZE`，无新任务 | 0.117 秒 |
| 每 0.4 秒继续传输的 PDF | 408，`IMAGE_FETCH_TIMEOUT`，已传 6,291,748 字节，无新任务 | 10.038 秒 |

90 MiB 文件要在 10 秒内下载完，平均净速率至少需 9 MiB/s，还需为建连等开销留余量。慢源可先上传文件再引用 `artifact_id`。未测公网满额下载或四路满额并发的内存峰值。

## 发布、回退与清理

- 在原生产镜像上仅替换三个文件，逐个核对基线和候选摘要。隔离 PostgreSQL 的旧版、候选版、回退版演练确认旧版拒绝 90 MiB、候选版接受且多 1 字节被拒、回退版仍可读已保存文件。已应用的 27 项迁移与镜像一致。
- 模型冻结后确认新键返回 503，核实模型排空，暂停并确认无有效派发。仅重建 API、执行器和容量观察器。维护代次 420 → 421 → 422，暂停至恢复约 5.58 秒。9B Chat 和两款 Qwen4 Responses 恢复探针通过，随后开放文档受理。容量合计恢复为 24，原有 293 条同步 UNKNOWN 和其他模型的既有冻结保持不变。
- 三角色运行镜像 ID 为 `sha256:4ddf0dac0a5abfc7fccb361fdd5d3f9498aaafef1470e79cb0b56bdf716f43a5`。已核验健康状态、现役登记和原机回退材料。按[发布手册](../../../deploy/maas/UNLIMITED-OCR-2-CONTROLLED-RELEASE.md)冻结、排空后可据原机回退清单恢复旧镜像和环境文件顺序，再执行恢复探针并开放。此次未在生产回切。
- 两笔成功受理的测试均在领取前取消。按专属键、任务 ID、文件 ID 和摘要核对后删除，复查测试任务、输入记录和文件、尝试、派发及计量均为零。已移除临时容器、数据库和校验目录，保留发布记录、回退材料和维护审计。

## 本地复测

安装项目 MaaS 测试依赖及 [PDF 依赖](../../../requirements-document.txt)，将 `MAAS_TEST_DATABASE_URL` 指向独占、可销毁且库名以 `_test` 结尾的 PostgreSQL。测试会重建测试库的 schema。在仓库根目录运行以下命令，实测 20 项通过。持续慢传用例使用真实的 10 秒计时。

```sh
python -m pytest -q tests/maas/test_document_upload_integration.py tests/maas/test_url_tasks.py
```
