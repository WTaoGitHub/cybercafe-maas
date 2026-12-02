# Unlimited-OCR-2 经 GPUStack 连续解析 301 页 PDF

2026-12-02，北京时间。控制端客户端向 GPUStack 的 `/v1/chat/completions` 发出一笔非流式请求，模型为 `unlimited-ocr-2-nfs`。GPUStack 返回 HTTP 200。输入 301 页，输出 301 页。逐页核对记录号和独立校验码，301 对标记全部匹配原位置，缺页、重复页、错序页均为零。[机器核验结果](verification.json) · [长文档评测跟踪 #11](https://github.com/WTaoGitHub/cybercafe-maas/issues/11)

## 输入与计时

合成 PDF 每页含大字记录号、不同的四位校验码，以及一块真实可见的灰阶测试图。渲染时逐页读取源 PDF 的文字并核对标记，抽查第 1、151、301 页的渲染图。使用 pypdfium2 5.15.2，以 150 DPI 渲染成 PNG，再按页序编码为 Base64，使用与 MaaS 文档适配器相同的页提示、切图、生成预算及固定处理器。HTTP 请求体使用完整 JSON。本地到控制端的测试材料传输单独计时，两端核对请求体 SHA-256 后才发起推理。

| 测量项 | 实测 |
|---|---:|
| 源 PDF | 9,763,134 字节，301 页 A4 |
| 渲染尺寸 | 每页 1,241 × 1,754，合计 655,190,914 像素 |
| PNG 合计 | 36,941,088 字节 |
| 发给 GPUStack 的 JSON | 49,280,879 字节，47.00 MiB |
| 本地 PDF 渲染及请求组装 | 5.5238 秒 |
| 控制端发出 POST 至收完响应 | 282.431 秒，20:21:39 至 20:26:21 |
| 渲染、组包和 HTTP 阶段合计 | 287.9548 秒 |
| 上述三阶段加本地至控制端的测试材料传输 | 605.6968 秒，其中材料传输 317.742 秒 |
| HTTP 响应 | 66,805 字节，其中模型原始标记文本 47,850 字节、903 个版面块 |

HTTP 时长包含 GPUStack 转发、引擎等待与执行以及响应传输。各阶段之和不计人工核对和准备间隔。运行前生成合成 PDF 另耗时 0.1916 秒。MaaS 的受理、排队、后处理、结果落盘和计量不在本次路径内。

## 完整性与适用范围

请求前该部署有两个就绪副本。GPUStack 原生实例日志显示实例 626 在本次调用期间处理连续窗口。响应报告计划及完成 101 窗，100 个后续窗口使用了跨窗缓存，没有未启动或不完整的窗口，整份输出预算未耗尽。`finish_reason=stop`、`doc_split_complete=true`，首尾及中间全部页标记均通过独立核验。客户端未设置自动重试。

按 MaaS 现行配置，这份输入超过 10 页及 5,000 万总像素上限。它的 PNG 总量低于 64 MiB，JSON 低于 96 MiB，原生调用的 282.431 秒也低于 MaaS 配置的 600 秒单次执行时限。这些数值只描述这份短输出、低文字密度的样本。密集正文、财务表格或照片型扫描件会改变页图字节数和输出长度，需用相应样本确定可公开承诺的输入、结果和耗时范围。[MaaS 渲染预算](../../../maas_platform/document_render.py) · [文档适配器](../../../maas_platform/document_ocr.py)

## 复现

在项目根目录用 Python 3.11+ 运行。此次生成环境使用 pypdfium2 5.15.2、Pillow 13.0.0 和 reportlab 4.4.9。使用新目录生成输入，以已有受控推理凭据经 GPUStack 提交生成的 `request.json`，保存原始响应后运行核验。密钥、连接信息及完整原始输出不进入归档。

```sh
python -B tests/maas/fixtures/make_long_document_probe.py "$RUN_DIRECTORY"
python -B tests/maas/fixtures/verify_long_document_probe.py \
  "$RUN_DIRECTORY/manifest.json" "$RUN_DIRECTORY/response.json"
```
