# GPUStack 单请求解析近 100 MB、500 页 PDF 的边界实测

2026-12-03 北京时间，两份 PDF 各通过 GPUStack 的 `unlimited-ocr-2-nfs` 逻辑模型入口提交一次。照片扫描型和密集中文型都在上传请求体时收到 HTTP 413，响应正文均为 `Payload Too Large`。两个响应都没有 OCR 文档，返回页数、页序、正文和跨页表格质量均无法评分。这次测到了现网入口对这两份请求的拒绝，没有测出 SGLang 处理 500 页的耗时或容量上限。[核验数据](verification.json) · [E10 跟踪](https://github.com/WTaoGitHub/cybercafe-maas/issues/11)

| 实测项 | 照片扫描型 | 密集中文与跨页表格 |
|---|---:|---:|
| 原始 PDF，字节 | 98,357,467 | 98,330,116 |
| 页面数量 | 500 | 500 |
| 150 DPI 渲染后 PNG 合计，字节 | 786,512,219 | 312,644,556 |
| 完整 JSON 请求体，字节 | 1,048,726,096 | 416,902,508 |
| 请求体，MiB | 1,000.14 | 397.59 |
| 请求体相对原 PDF | 10.66 倍 | 4.24 倍 |
| 渲染及组包耗时，秒 | 171.3423 | 33.6869 |
| 渲染及组包进程峰值常驻内存，MiB | 175.02 | 168.62 |
| 客户端发出 POST 至读完 413 响应，秒 | 1.091 | 1.084 |
| 渲染、组包、HTTP 合计，秒 | 172.4333 | 34.7709 |
| 客户端完成写入网络连接的字节 | 113,246,208 | 113,246,208 |
| HTTP 响应，字节 | 17 | 17 |

每份含 500 张 1,241 × 1,754 页图，合计 1,088,357,000 像素。专用渲染容器使用 Linux、pypdfium2 5.15.2、Pillow 13.0.0、2 CPU、2 GiB 内存，分页面编码并顺序写 JSON。本表内存指这项工作的进程峰值。MaaS 现有的整份内存组包、入口进程以及推理副本的峰值需要单独测量。总耗时按渲染、组包和 HTTP 相加，文件生成、测试材料传输和校验另计。

## 样本和测量路径

- 照片型使用四幅有公开授权的真实照片，每页取两幅裁切、排版，将编号和校验码一起栅格化成整页 JPEG，共生成 500 页。源 PDF 逐页确认只含一张 JPEG，并逐页比对编号像素。抽查第 1、251、500 页的图像。不同页面来自同一组照片。[样本生成器及素材校验值](../../../tests/maas/fixtures/make_photo_scan_500.py) · [照片来源及授权](https://scikit-image.org/docs/stable/api/skimage.data.html)
- 中文型每页含 456 个正文汉字、三行四列表格和一幅可见的灰度观测图。四段模板按页变换字段及顺序，166 个三页窗口边界都安排了续表。源 PDF 核对全部页号、校验码、正文和 1,500 行表数据，抽查第 3、4、500 页的渲染图。测试包在控制端还原后与本机 PDF 的 SHA-256 相同。[样本生成器](../../../tests/maas/fixtures/make_dense_zh_500.py)
- 在控制端以同一 PDF 渲染和组包程序生成两个完整 JSON，核对 SHA-256 后依次提交至 GPUStack 的 `/v1/chat/completions`。客户端声明完整的 `Content-Length`，发送未经压缩的 JSON，单次 POST，不自动重试。既有 MaaS 任务接口和前置限制没有参与此次调用。[渲染器](../../../tests/maas/fixtures/render_gateway_500.py) · [提交工具](../../../tests/maas/fixtures/run_gateway_document_probe.py)
- 北京时间 10:27:20 照片请求开始，10:27:21 收完响应。10:28:15 中文请求开始，10:28:16 收完响应。分别在每次发起前及两次调用后通过 GPUStack 查询，两个副本均为运行状态，重启计数均为零。所取两个实例日志尾部最近时间均早于本次测试。

## 对 100 MB、500 页目标的影响

这两份文件都满足原文件不超过 100,000,000 字节、页数不超过 500 的条件。当前编码产生的 JSON 分别超过 MaaS 的 96 MiB 限额，也都被 GPUStack 入口拒绝。上一轮同一路由对 49,280,879 字节的完整 JSON 返回了 301 页。本次较小的失败请求是 416,902,508 字节。两次的 108 MiB 写入量表示客户端已经交给网络栈的数据，不能当作网关精确阈值。管理 API 的模型路由详情未列出请求体大小配置。[301 页成功对照](../20261202-gateway-301p/REPORT.md) · [MaaS 请求大小检查](../../../maas_platform/document_ocr.py)

下一项可独立验证的取舍是让客户保留一个任务，按渲染字节预算通过 GPUStack 提交若干段。段间上下文会重新开始，即使最终页数正确，跨段续表也需要用相同的行值真值单独验证。另一条路径是通过 GPUStack 支持的配置或输入形式保留整份请求，并验证网关和副本端的内存承载能力。两条路径均待验证。

## 复现

精确的 JSON 字节数和哈希对应本次 Linux x86_64 镜像。渲染端使用 Python 3.11.17、PDFium 159.0.8149.0 和 zlib 1.3.1。相同 PDF 在 macOS 上用相同版本的 Python 包渲染时，抽查的八张 PNG 哈希都与 Linux 不同。

生成阶段使用 ReportLab 4.4.9 和 Pillow 13.0.0。中文样本使用 Arial Unicode MS 1.01x，字体 SHA-256 为 `876af2cd4854644e7f3e7feb2f688997fdb3343c6df6693611209c9dfb47ccec`。替换字体会影响排版、哈希和请求大小。复现照片型输入时，使用生成器文档指定版本、文件名及 SHA-256 的四个 PNG。生成字体和照片分别由运行者提供。以下命令在项目根目录运行，使用新建的私有工作目录。

```sh
mkdir -p "$RUN/photo" "$RUN/dense"
python -B tests/maas/fixtures/make_photo_scan_500.py "$RUN/photo/probe.pdf" --seeds "$PHOTO_SEEDS"
python -B tests/maas/fixtures/make_dense_zh_500.py make "$RUN/dense" --font "$ZH_TTF"
python -B tests/maas/fixtures/render_gateway_500.py "$RUN/photo/probe.pdf" "$RUN/photo/rendered"
python -B tests/maas/fixtures/render_gateway_500.py "$RUN/dense/probe.pdf" "$RUN/dense/rendered"
```

使用现有授权凭据设置 `GPUSTACK_BASE_URL` 和 `GPUSTACK_API_KEY`。对选定的 `CASE`（photo 或 dense）调用提交工具，查看 `state.json`。只有收到包含 OCR 文档的成功响应时才进入页序和中文内容评分。可用的中文评估分别检查正文有序汉字覆盖率、每页四列表格数据及次序，以及整份 Markdown 是否将跨窗六行合并到同一张表。[中文核验器](../../../tests/maas/fixtures/verify_dense_zh_500.py)

```sh
python -B tests/maas/fixtures/run_gateway_document_probe.py "$RUN/$CASE/rendered/request.json" "$RUN/$CASE/http"
python -B tests/maas/fixtures/verify_long_document_probe.py "$RUN/$CASE/rendered/manifest.json" "$RUN/$CASE/http/response.bin"
python -B tests/maas/fixtures/verify_dense_zh_500.py "$RUN/dense/truth.json" "$RUN/dense/http/response.bin"
```
