# OVIS-INC-004 · OvisOCR3 冷启动时模型先可见，推理端口后监听

2026-12-18，北京时间 · [#147](https://github.com/WTaoGitHub/cybercafe-maas/issues/147) · [发现问题的 #146 验收](../../../docs/framework/MODEL-DETAIL.md#live-acceptance)

**结论**　GPUStack 2.2.3 的 OvisOCR3 自定义后端没有配置启动健康检查。新实例在引擎监听前就进入了可用列表，网关将首次推理请求发到了尚未监听的端口。隔离部署配置 `health_check_path: /health` 后，两轮首调用均成功。现役后端和部署清单保持原值，正式修复待执行。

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

- [OvisOCR3 后端](../../../deploy/gpustack-models/backends/OvisOCR3-vLLM-engine-custom.yaml#L3)使用自定义入口，健康路径为空。[模型](../../../deploy/gpustack-models/models/ovisocr3.yaml)没有设置覆盖项 `GPUSTACK_MODEL_HEALTH_CHECK_PATH`。虽然实际运行 vLLM，GPUStack 仍按自定义后端处理。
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

## 处置建议

1. 通过 GPUStack 管理接口将现有后端的 `health_check_path` 改为 `/health`，同步更新仓库清单。变更前再次检查该后端的所有引用，本次只发现 OvisOCR3。保留原版本配置。[清单工具](../../../deploy/gpustack-models/apply.py#L174-L180)对已存在的后端仅比对，发现差异会停止。
2. 在现役模型下一次启动或重建时验证。就绪前检查目录、详情和派发额度，就绪后核验首次真实任务、结果和收据。已处于运行中的实例会跳过该启动检查。
3. 这个检查解决启动过早放行，无法保证后续每次推理成功，也不能解决 #1 的网络链路问题。无需增加 MaaS 轮询、直连引擎、固定延时或自动重试。
