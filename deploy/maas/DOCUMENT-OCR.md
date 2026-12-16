# 文档异步任务接入

**2026-11-16 M2受控试点已交付并开放。** 用户明确要求忽略中文场景质量未达标的阻断后，完成容量、备份恢复、回退和开放观察，详见[M2报告](../../results/unlimited-ocr-2/20261116-m2-release/REPORT.md)。[原停止记录](../../results/unlimited-ocr-2/20261116-m2/REPORT.md)及质量失败保留。复用现有 `/maas/v1/artifacts`、`/maas/v1/tasks`、任务取消、结果下载和usage查询；不新增PDF专用API。新模型使用运维提供的独立文档Base URL，原forDownStream Key可沿用。模型服务M1见[验收报告](../../results/unlimited-ocr-2/20261116-m1/REPORT.md)。

单请求 PDF 契约覆盖无加密、1–10 页且最多 90 MiB（94,371,840 字节）的 PDF。入口对原始字节流计数，格式、页数和项目存储配额校验通过后才发布输入 artifact。应用超出上传预算返回 HTTP 413 `INPUT_SIZE`，入口代理也可能先返回通用 HTTP 413。PDF 允许 150 或 200 DPI，默认 150。`requirements-document.txt` 固定的 pypdfium2 按实际渲染尺寸执行每页 10,000,000 像素、整份 21,770,000 像素的上限，编码为 8 位 RGB PNG，累计 PNG 不超过 64 MiB。最终路由模型名参与完整 JSON 组包，推理请求体最多 96 MiB。像素或组包超限均在推理派发前拒绝。PNG/JPEG 继续使用原始像素，沿用 10 MiB/20MP 图片限制和 EXIF 方向归一化。[设计与验收项](../../docs/framework/UNLIMITED-OCR-2-PLAN.md#single-request-pdf)

PDF解析/渲染在独立进程执行：Linux地址空间512 MiB、CPU时间15秒、单文件64 MiB、64个文件描述符；外层检查墙钟期限（检查5秒、渲染30秒）和任务取消。每进程最多一个预处理任务，忙时返回429。Linux父进程退出会杀死预处理子进程；正常、取消及错误路径清理私有临时目录。部署文档容器还须使用有界tmpfs及cgroup，进程被强杀后由容器重启清除其临时卷；此约束不代表VM重启验收。

本机测试：安装 `requirements-maas.txt` 和 `requirements-document.txt` 后执行 `python -m pytest tests/maas/test_documents.py -q`。测试覆盖真实PDF渲染、损坏/加密/超页数/像素预算、取消清理及图片方向；本机测试不替代Linux、GPU及实际下游验收。本次固定配置的实测范围见M2报告。

逻辑模型为 `document.unlimited-ocr-2`。模型、SGLang 运行镜像、上游后处理器和 PDF 渲染配置版本纳入任务模型指纹。发布新版前先排空旧版文档任务，再联合切换 MaaS 代码与 catalog 中的 `revision` 和 `document_profile`。文档任务沿用异步 API 的 `max_attempts`，范围为 1–3，默认 2，包含首次尝试。调用方可指定 1–3,600 秒的任务总期限，默认 900 秒，包含排队、执行、重试和结果发布。每次尝试最多 600 秒，受整份任务的剩余期限约束。心跳与任务租约沿用公共执行链。 [登记模板](catalog.document.example.json)

通过统一 MaaS 入口异步提交文档。PDF、PNG 或 JPEG 使用 `input.document` 中的一种来源。三种方式的整个 JSON 请求体默认最多 20 MiB，包含 Base64 字符串和其他字段。

| 字段 | 输入与限额 |
|---|---|
| `artifact_id` | 引用同 project 已上传且未过期的文件。PDF 上传限额为 90 MiB。 |
| `document_base64` | 严格的裸 Base64 或 PDF/PNG/JPEG data URL。解码后的文件默认最多 10 MiB。 |
| `document_url` | 公开 HTTP(S) 文件 URL。PDF 最多 90 MiB，PNG/JPEG 默认最多 10 MiB。共用图片 URL 的公网地址检查、10 秒下载预算和全局／每 project 4 个下载槽。 |

URL 下载在受理前使用内存缓冲，按文件头选择字节上限，再校验完整内容。4 路同时下载 90 MiB PDF 时，文件数据合计可达 360 MiB，内存峰值还包括缓冲区复制和校验开销。下载超时不创建任务。源站较慢时可先上传 PDF，再用 `artifact_id` 提交。

内嵌或远程文档由 MaaS 在受理前校验并保存。同键重提沿用原请求体，已受理的 URL 不重复下载。下面使用 `artifact_id` 示范提交。

```json
{
  "model": "document.unlimited-ocr-2",
  "input": {"document": {"artifact_id": "art_REPLACE_WITH_UPLOADED_ID"}},
  "parameters": {"dpi": 150},
  "timeout_seconds": 900,
  "max_attempts": 2
}
```

上传 `POST /maas/v1/artifacts` 使用 `Content-Type: application/pdf` 和原始PDF字节；新任务 `POST /maas/v1/tasks` 必须提供稳定的 `Idempotency-Key`。同键重提交返回已登记的任务。GPUStack 原生调度模式下，执行结果进入 UNKNOWN 时，仍有次数且未取消或到期的任务会用新尝试重新进入队列，继续使用原任务 ID。每次重试仍由 GPUStack 选择副本。沿用查询、取消与结果下载路径。自动校验脚本 [verify_document_task.sh](../../examples/verify_document_task.sh) 需要Python3和curl；无Python的实际下游容器使用[纯curl步骤及请求文件](../../examples/verify_document_task.curl.md)。

结果JSON的 `outputs.schema_version` 为 `unlimited-ocr-2.document.v1`，包含输入顺序的页面、渲染尺寸和源尺寸、版面块、原始标记与Markdown。块的bbox在方向归一化后的渲染页面中使用0–1000坐标，未提供行置信度。首版不生成裁剪图，转换器的悬空图片链接替换为 `[image omitted]`，只登记一个结果artifact。下游显示原文或Markdown时应按不可信文档内容处理。

2026-12-07，空白页修复随 `document_profile=pdfium5.15.2-pages10-pixels21770000-rgb8-json-v3` 受控上线。MaaS 结合渲染确认的纯白页与引擎的窗口裁剪计数，恢复被裁掉的空白位置。无法确认页位时，任务返回 `OUTPUT_INVALID`。逐页使用 `outputs.pages`，整份阅读使用 `outputs.markdown`。`outputs.raw_output` 原样保留引擎响应，其中的页标记仍可能偏移。自动合表暂不作为交付承诺。 [现网上线验收](../../results/unlimited-ocr-2/20261207-production-blank-page-alignment/REPORT.md)

任务、结果 artifact、计量事件和页收据在同一成功事务内提交。`/maas/v1/tasks/{id}`（任务详情在有最终收据时）、`/maas/v1/tasks/{id}/usage`、`/maas/v1/usages/{id}` 和 `/maas/v1/usages` 均返回完整收据（含 `successful_pages` 与 `tokens`）；仅 `/maas/v1/tasks/{id}` 支持 `?usage_type=pages|tokens` 单维度筛选。失败、取消、结果未提交或 UNKNOWN 均无成功页收据。

文档 token 收据只读取 `usage.document_tokens`。输入和输出均为 0 至 `2^63-1` 的整数时，收据为 `tokens.status=available`，显式 `usage_type=tokens` 返回这两个计数。缺失或无效时，两项为 `null`，显式 token 查询返回 HTTP 422 `USAGE_TYPE_UNSUPPORTED`，仍可查询成功页数与 OCR 结果。能力接口公布 `pages` 与 `tokens`（需随新版 MaaS 发布到现网生效），历史收据中的 `DOCUMENT_WINDOW_USAGE_UNVERIFIED` 保持可读。 [正式上线验收](../../results/unlimited-ocr-2/20261207-production-document-token-receipt/REPORT.md)

发布时使用独立任务数据库、artifact目录、绑定文件及执行器，预算固定为单份文档执行。旧OCR使用原入口与原配置；独立库使新模型UNKNOWN隔离不阻断旧模型。新模型不自动加入副本调节器，也不自动放开所有本地Key。GPUStack的All models权限与MaaS本地binding分别校验。

## 当前运行与回退

2026-12-03，文档任务已由统一 MaaS API 和执行器处理。旧 M2 的三个容器已在逐项重建验证后回收，历史 GC 已停用。当前维护使用统一入口及其原机回退流程。[现役 MaaS 核心手册](control-plane/stacks/maas-core/README.md) · [旧 M2 归档](control-plane/archive/README.md)

2026-12-04 17:31:59（北京时间），新版文档规格通过同库受控发布开放，当次发布的 PDF 上传上限为 90,000,000 字节。沿用现有客户入口、项目授权和任务库，150 和 200 DPI 均已完成实际任务和用量验收。[受控发布与回退手册](UNLIMITED-OCR-2-CONTROLLED-RELEASE.md) · [上线记录](../../results/unlimited-ocr-2/20261204-controlled-release/REPORT.md)

2026-12-04 18:23:22（北京时间），现网客户入口和 MaaS 应用同步生效 **90 MiB（94,371,840 字节）** 的 PDF 上传上限。实际客户入口验证恰好 90 MiB 上传成功，多 1 字节返回 413，边界文件完成了单页任务、结果下载和成功页计量。[90 MiB 上线验收](../../results/unlimited-ocr-2/20261204-pdf-90mib-release/REPORT.md)

### 后端裁切模式

Unlimited-OCR-2 由 MaaS 服务端固定发送 `images_config.crop_mode=true`（gundam）。下游文档任务的 `parameters` 仅接受 `dpi`，PDF 默认 150 DPI，也可选 200 DPI。

2026-12-04 对照选取招商银行 2024 年审计报告原 PDF 第 11、13、24、25 页，覆盖两页扫描报表和两页带文本层的密集附注。真值包含 1,786 个附注汉字及 14 行的 28 个报表关键数值。四组在同一张独占的 RTX 4080 SUPER 上通过 GPUStack 暖态串行各跑一次，每组均完整返回 4 页和 2 个窗口。

| DPI | `crop_mode` | 附注汉字编辑数 | 报表关键数值正确 | GPUStack 请求耗时 |
|---:|---|---:|---:|---:|
| 150 | true | 0 / 1,786 | 28 / 28 | 61.37 秒 |
| 150 | false | 1 / 1,786 | 27 / 28 | 54.49 秒 |
| 200 | true | 0 / 1,786 | 28 / 28 | 56.08 秒 |
| 200 | false | 1 / 1,786 | 27 / 28 | 54.01 秒 |

两档 `false` 均重现同一个汉字误识和同一个 2023 年末股东权益金额误读。四组请求时段的整卡显存采样峰值均为 10,748 MiB，采样间隔 5 秒。结果支持固定 `true`，结论范围为所选页、字段和此次串行测试条件。 [实测报告](../../results/unlimited-ocr-2/20261204-real-pdf-crop-mode/REPORT.md) · [Issue #11](https://github.com/WTaoGitHub/cybercafe-maas/issues/11)

### 历史 M2 试点操作记录

文档API/执行器使用registry仓库 `maas/document-ocr`、tag `m2-20261116-31eaaa2`，immutable digest `sha256:fa05b3688f1c9b5e73d308807e6210b8f16a3a1e349628ab4b5fd91de70a96cb`。真实registry地址由受控部署配置提供；另保存私有离线镜像归档。GPU运行镜像及模型revision继续按M1固定，不以CPU服务重建为由停止GPU实例。

文档API和执行器各2GiB/2CPU/128 PID，root只读、tmpfs 256MiB；执行器停止预算630秒。以下操作只针对文档试点。`DOCUMENT_PILOT_ROOT`由运维提供，指向含 `nginx/open.conf` 和 `nginx/closed.conf` 的私有部署目录；`DOCUMENT_CREDENTIAL_ID`为该试点登记的credential ID。先关闭新提交，再暂停派发：

```sh
set -eu
: "${DOCUMENT_PILOT_ROOT:?set the private document pilot directory}"
docker exec maas-document-edge-m2 nginx -t -c /etc/document-nginx/closed.conf
install -o 101 -g 101 -m 600 "$DOCUMENT_PILOT_ROOT/nginx/closed.conf" \
  "$DOCUMENT_PILOT_ROOT/nginx/nginx.conf"
docker kill --signal HUP maas-document-edge-m2
docker exec maas-document-api-m2 python -m maas_platform.cli pause \
  --reason 'Document pilot maintenance'
docker exec maas-document-api-m2 python -m maas_platform.cli drain-status
```

检查 `managed_requests_drained=true`、active/backend/sync活动为空；排队任务保留。历史查询与下载继续可用。存在UNKNOWN时维持隔离并人工核查后端证据；不能据客户端断开或暂停命令自动认定GPU计算终止。若需停止已排空的CPU执行器，使用 `docker stop --time 630 maas-document-executor-m2`；此操作不属于VM或GPU worker重启。

恢复前保持入口关闭；若此前停止了CPU执行器，先在暂停状态下执行 `docker start maas-document-executor-m2`。通过持久的真实推理探针验证模型，再打开提交：

```sh
: "${DOCUMENT_CREDENTIAL_ID:?set the registered pilot credential ID}"
docker exec maas-document-api-m2 python -m maas_platform.cli resume \
  --credential-id "$DOCUMENT_CREDENTIAL_ID" \
  --probe-image /run/document-secrets/recovery-probe.png
docker exec maas-document-edge-m2 nginx -t -c /etc/document-nginx/open.conf
install -o 101 -g 101 -m 600 "$DOCUMENT_PILOT_ROOT/nginx/open.conf" \
  "$DOCUMENT_PILOT_ROOT/nginx/nginx.conf"
docker kill --signal HUP maas-document-edge-m2
```

首版回退保留当前M2查询版本以读取历史页收据。DB、artifact、catalog/bindings、私钥/pepper及配置按受控备份恢复；先在独立库、独立文件目录和无执行器的新实例中验证历史查询、文件哈希和计量，再决定接续。不得修改历史revision、删除原任务或将旧OCR镜像直接作为已验证的文档查询回退。此次独立恢复演练通过，不包含空机/异机灾备或无人值守GPU恢复。
