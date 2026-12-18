# OVIS-INC-004 · OvisOCR3 冷启动时模型先可见，推理端口后监听

2026-12-18，北京时间 · [#147](https://github.com/WTaoGitHub/cybercafe-maas/issues/147) · [发现问题的 #146 验收](../../../docs/framework/MODEL-DETAIL.md#live-acceptance)

**结论**　GPUStack 2.2.3 曾在 OvisOCR3 的推理端口监听前就把实例标为就绪，导致首次推理连接被拒绝。测试环境现役后端和仓库清单已启用 `health_check_path: /health`。[现役模型两轮验收](#live-fix)均通过，启动期间没有提前派发，首次推理各执行一次并成功计量。

## 原请求和历史问题的区别

网关的 `UF` 表示与上游建立连接失败。需要同时查看连接目标、失败原因和耗时才能区分两个请求。

| 维度 | [#1 原始记录](../../../docs/issues/GW-20261028-001.md#关键日志) | 本次 OvisOCR3 |
|---|---|---|
| 时间 | 10 月 28 日 20:23:38.398 | 12 月 18 日 12:08:22.350 |
| 上游目标 | worker 代理，由它再转发给模型 | GPUStack 网关直接选择 OvisOCR3 实例的推理端口 |
| HTTP、标记、用时 | 503、UF、3,023 毫秒 | 503、UF、15 毫秒 |
| 连接错误 | `local_connection_failure` | `remote_connection_failure`、`delayed_connect_error:_111` |
| 上游 HTTP 服务时间 | 无 | 无 |
| 网关请求 ID | `b3ab8c65-7d57-4f33-9595-b6183148824b` | `6d08e963-9457-4038-a467-b7edf29ab697` |

本次的错误码 111 对应 [ECONNREFUSED](https://man7.org/linux/man-pages/man2/connect.2.html)，即连接被拒绝。原故障窗口的时间线给出了直接原因。

1. 12:08:07.839，GPUStack 更新 OvisOCR3 路由。12:08:14 已观察到实例为 `running`，目录列出了该模型。
2. 12:08:21.908，MaaS 受理图片任务。12:08:22.350，执行器通过 GPUStack 提交推理，网关连接实例失败。详情请求成功，异步任务随后以 `UNKNOWN_BACKEND_ACTIVITY` 失败。未自动重放，未产生成功收据。
3. 12:08:50，vLLM 加载完权重。12:09:39，实例日志才报告服务监听和启动完成。首次请求早了约 77 秒。
4. 12:09:52.385，独立请求命中同一实例、同一端口，网关记录 `via_upstream`、200、2,911 毫秒，请求 ID 为 `5418dd0c-0f5b-4e86-80d9-0199979b2924`。

两次故障按不同原因跟踪。10 月另行复现并修复了[防火墙误丢返回包的缺陷](../../maas-gateway-503-followup-20261029/REPORT.md)。当时未保存原始请求的源端口，无法追溯确认触发条件。此次实测不改变 #1 的关闭条件。

## 详情和派发为什么都会提前放行

- 故障发生时，[旧后端清单](https://github.com/WTaoGitHub/cybercafe-maas/blob/c187c98bf8ee255264e74bbc14d090003780546c/deploy/gpustack-models/backends/OvisOCR3-vLLM-engine-custom.yaml#L3)的健康路径为空。[模型](../../../deploy/gpustack-models/models/ovisocr3.yaml)没有设置覆盖项 `GPUSTACK_MODEL_HEALTH_CHECK_PATH`。虽然实际运行 vLLM，GPUStack 仍按自定义后端处理。
- GPUStack 2.2.3 的 [is_ready](https://github.com/gpustack/gpustack/blob/v2.2.3/gpustack/worker/serve_manager.py#L1741-L1789) 在自定义后端路径为空时直接通过。配了路径才执行 GET，单次超时为 1 秒，只在 HTTP 200 时通过。[启动流程](https://github.com/gpustack/gpustack/blob/v2.2.3/gpustack/worker/serve_manager.py#L440-L477)随后将实例标为运行中。vLLM 0.22.1 的 [GET /health](https://github.com/vllm-project/vllm/blob/v0.22.1/vllm/entrypoints/serve/instrumentator/health.py#L20-L33) 会检查引擎健康状态。
- GPUStack 统计[就绪副本](https://github.com/gpustack/gpustack/blob/v2.2.3/gpustack/server/controllers.py#L823-L834)，据此[启用路由目标](https://github.com/gpustack/gpustack/blob/v2.2.3/gpustack/server/controllers.py#L3014-L3025)，[普通目录](https://github.com/gpustack/gpustack/blob/v2.2.3/gpustack/routes/openai.py#L95-L112)列出有就绪目标的模型。
- MaaS 的[模型详情](../../../maas_platform/model_discovery.py#L51-L65)查询当前目录并鉴权，通过后才拼入能力快照。[推理准入](../../../maas_platform/capacity.py#L181-L201)另用 GPUStack 的就绪副本数计算可派发额度。两处都受过早就绪影响。刷新能力快照不会改变任何一个就绪判断。

## 隔离实测

在测试环境通过 GPUStack 原生 API 创建受限的临时后端和模型路由，只有专用测试账号获得授权。除名称和访问范围外，复用现役镜像摘要、模型来源、启动命令、参数和环境，唯一与就绪相关的变更是将后端顶层健康路径设为 `/health`。两轮均由 GPUStack 自动选卡，零副本启动到一个副本。使用[双语图片](../../../e2e/data/ocr-bilingual.png)和 [OvisOCR3 请求格式](../../../maas_platform/ovis_ocr.py#L111-L131)，仅通过 GPUStack 逻辑模型入口发起推理。

每约 0.5 秒采样实例状态、就绪副本数、就绪目标数和测试凭据的 `GET /v1/models`。首次发现模型时立即提交一次推理，未加固定等待或自动重试。表中的时长从发起扩容开始，到客户端首次观察到模型为止，包含调度、模型加载及采样间隔。

| 轮次 | vLLM 开始监听 | 首次观察到目录可见 | 等待时长 | 首请求与网关用时 | 网关请求 ID |
|---|---|---|---:|---|---|
| 首次启动 | 12:28:05 | 12:28:09.575 | 98.22 秒 | 200，2,481 毫秒 | `4ceb65e6-b86a-4b94-94b7-2f3577d03ac9` |
| 缩至零后重建 | 12:29:57 | 12:30:00.484 | 82.88 秒 | 200，2,315 毫秒 | `52ca73ac-1562-4a39-823a-28468df85b9f` |

- 两轮启动期间均采到 `starting`、就绪副本和目标均为 0、目录不可见。实例日志依次显示服务启动完成、GPUStack 原生 `GET /health` 返回 200、首次推理 POST 返回 200。两次识别都包含完整的中英文测试文字。
- 第一轮首请求由网关转给 GPUStack 服务。第二轮首请求由网关直接选中模型实例，与原故障的目标类型一致。随后额外一次独立请求也直达该实例并返回 200。
- 验证范围为 GPUStack 原生就绪与推理链路。未把临时路由加入 MaaS 客户目录，未修改现役模型、后端、调节器或网关。测试副本、路由、后端、用户、密钥和用量记录已移除，原 OvisOCR3 保持零副本。

<a id="live-fix"></a>
## 测试环境现役模型修复与验收

13:47:34，通过 GPUStack 管理接口更新现有的 `OvisOCR3-vLLM-engine-custom`。变更前确认它仅有 `native-entry-r1` 一个版本，仅供 `ovisocr3` 使用，没有健康路径覆盖项。更新后读回比对，除更新时间外，只有后端顶层的 [健康路径](../../../deploy/gpustack-models/backends/OvisOCR3-vLLM-engine-custom.yaml#L3)从 `null` 改为 `/health`。镜像、权重、启动参数、自动选卡、路由权限 `authed` 和推理协议保持不变。

[清单工具](../../../deploy/gpustack-models/apply.py#L189-L195)不会改写已有后端。使用新清单在线预览，更新前只报告 `Backend mismatch: health_check_path`，更新后和两轮缩容后都返回 `matched`。本地测试依赖 PyYAML。在仓库根目录运行 `python3 -B tests/test_gpustack_deployment.py -v`，12 项通过。[回归断言](../../../tests/test_gpustack_deployment.py#L244-L254)在旧清单上失败，覆盖新建后端的健康路径和已有后端配置不一致时停止写入的行为。

两轮均由 GPUStack 将现役模型从零启动到一个副本。使用专用测试身份，经 MaaS 客户入口向 `POST /maas/v1/tasks` 提交[双语图片](../../../e2e/data/ocr-bilingual.png)，指定 `model=OvisOCR3`、文本输出和 `max_attempts=1`。每轮只提交一次。以下时间均为北京时间。详情可见时间含轮询间隔，第一轮取 MaaS 监测端首次观测值，第二轮取提交任务的客户端首次观测值。

| 场景 | 开始扩容 | vLLM 开始监听 | 详情首次返回 200 | MaaS 受理任务 | 网关收到首次推理 | 网关结果 |
|---|---|---|---|---|---|---|
| 启动期间提交 | 13:50:13.115 | 13:51:33 | 13:51:36.431 | 13:50:14.716 | 13:51:37.948 | 200，2,325 毫秒 |
| 缩至零重建，客户查到详情立即提交 | 13:52:18.252 | 13:53:37 | 13:53:38.832 | 13:53:38.851 | 13:53:40.127 | 200，2,310 毫秒 |

- 两轮启动期间均观察到就绪副本和可用路由目标为 0，GPUStack 和 MaaS 的模型列表中没有 OvisOCR3，详情返回 404。实例日志依次记录服务启动完成、`GET /health` 返回 200、首次推理 POST 返回 200。两次网关均直连新实例，覆盖原故障路径。
- 第一轮任务已受理，状态为 `QUEUED`，尝试次数为 0。此时没有执行记录，也没有后端请求。13:51:36.865，详情已可查，MaaS 的可派发额度仍为 0。额度变为 1 后，执行器于 13:51:37.842 领取任务，13:51:37.926 记录派发。网关请求 ID 为 `dabd72f2-23b5-48c6-a742-add39da5f4f8`。
- 第二轮从 GPUStack 实例日志首次读到健康检查 200 的时间为 13:53:38.536，随后于 13:53:38.585 采到就绪副本和目标均为 1。客户于 13:53:38.832 查到详情并立即提交。MaaS 等待额度更新，于 13:53:40.055 领取任务。网关请求 ID 为 `1c7d522e-244f-4273-b5b6-0182c520181f`。
- 两个任务均为 `SUCCEEDED`，后端活动均为 `COMPLETED`。任务详情和下载产物内容一致，均识别出中英文测试文字。产物中的计量 ID、按任务查询和按收据 ID 查询的结果一致，每张图片各计量一次。共两次尝试、两份成功收据，无自动重放。

### 恢复与回退

验收后恢复零副本，详情返回 404。副本调节器保持暂停，代次仍为 20。原有三个 Qwen 实例保持运行。临时凭据绑定已撤下，MaaS 使用原发布配置恢复，三项探测通过。测试任务、产物、收据、账号、密钥和测试用量已清理。GPUStack 启动后自动补录的 `meta.max_model_len=16384` 保留，未改变部署参数或 MaaS 能力快照。

控制平面的私有发布记录 `ovis-health-147-1218-0542` 保存了修改前的后端配置、回退说明和验收结果。若必须回退，先在零副本下确认共享范围及其他配置没有变化，再通过 GPUStack 管理接口恢复原后端配置，同步回退清单和相关断言并重新比对。恢复空路径会重新引入冷启动风险。

此次验收只覆盖启动就绪与首次推理。运行中仍可能遇到其他故障，原始 [#1](https://github.com/WTaoGitHub/cybercafe-maas/issues/1) 的代理连接问题继续单独跟踪。
