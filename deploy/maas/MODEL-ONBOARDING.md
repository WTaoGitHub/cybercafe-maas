# MaaS 多模型配置接入与共库验证

2026-11-18 · [统一接入与迁移跟踪 #62](https://github.com/WTaoGitHub/cybercafe-maas/issues/62)

## 长期架构决策

2026-12-17 确认，**长期只维护一套 MaaS，各模型共用一个 PostgreSQL 业务任务库**。新增模型接入现有 MaaS，沿用统一的任务、权限和计量机制。旧文档库仅用于历史归档。

接入统一任务框架的异步模型共用[按模型冻结、检查排空和恢复受理](TASK-CUTOVER.md)的能力。[同库发布](UNLIMITED-OCR-2-CONTROLLED-RELEASE.md)继续保留本库任务的项目内幂等保护。跨库切换工具和旧库幂等键占位分两阶段退役，见 [#123](https://github.com/WTaoGitHub/cybercafe-maas/issues/123)。

### GPU 模型接入

共用测试环境的新 GPU 模型使用 GPUStack 原生路由和就绪副本。MaaS 目录和容量池绑定其模型与路由，按现有入口验证推理、成功计量和副本重建。UNKNOWN 按现行策略留档并释放额度。[现役接入及验收](../../docs/framework/DYNAMIC-CONCURRENCY-IMPLEMENTATION.md#三个现役模型切换)

### 历史故障恢复试点

以下步骤描述 v2.2.3 的接入方式。v2.3.1 的目标是让现有及新增模型经 GPUStack 统一暴露执行状态，迁移前须验证替代接口和原有故障恢复行为。[升级验收计划](../../docs/framework/ENHANCEMENTS.md#e8-231-interaction-boundary)

在完成存量模型迁移的部署中设置 `MAAS_REQUIRE_MODEL_RECOVERY=1`。此配置让所有上游模型（包括今后新增的目录条目）默认强制执行守卫和宿主证明，显式关闭任一项会使候选目录校验失败。上线前用候选目录运行 `Settings.from_env().catalog()`。缺少已验证派发范围的路由无法开始同步或异步推理。

PP、Ovis、Unlimited 以及后续 GPU 模型共用执行守卫和宿主机见证协议。新模型上线时按以下条件接入。

1. 在真实引擎首次 GPU 操作前取得唯一授权。完成回执覆盖整个推理过程，包括子进程和异常清理。将待投递回执写入 worker 私有目录。守卫的 `from_env` 使用模型自己的环境变量前缀。
2. 在签名 worker release 的 `worker_runtime.images` 条目中固定 OCI 摘要、真实入口参数、`execution_env_prefix`、`receipt_uid` 和 `"runtime_witness":{"routes":["实际 GPUStack 路由名"]}`。worker 以非特权模式运行匹配的镜像。宿主机通过对端 PID、容器和 cgroup 核对真实进程。跨容器或跨机执行的模型需要覆盖所有执行进程才能使用这个结清条件。
3. 在容量策略中绑定实际模型、路由和守卫版本。使用 `python -m scripts.maas.runtime.reconcile_pp_quarantine --all-guarded --intent <容量观察器输出文件>`，针对每条路由独立撤下隔离 GPU。核对 Higress 已生效的首次派发、重试和回退目标。单副本模型隔离后需要等待恢复或新的健康副本。
4. 先只读验证原进程存在、长时间失联、原进程退出。通过后，在同一上游的全部 MaaS 目录条目配置 `"execution_guard":true,"runtime_recovery":true`。此时领取 GPU 必须有宿主签名运行身份和有效派发范围。已有活动沿用原有证据。
5. 按公开入口制造故障，逐笔核对健康卡实际授权、原任务尝试次数、释放次数、成功计量和从 UNKNOWN 到验签结清的 P95。PP 验同步和异步，Ovis 和 Unlimited 验公开的异步入口。通用规则回归位于 `tests/bootstrap/test_worker_runtime.py` 和 `tests/maas/test_runtime_recovery.py`。

旧执行结清采样和启动会话观察已经退役。当前上线流程参见[运维手册](../../docs/handbooks/OPERATIONS.md#13-新增模型上线与回退)。

一套支持文档依赖的 MaaS API、同版本执行器和一个 PostgreSQL 任务库可以使用同一份模型目录承载图片与文档 OCR。模型在 GPUStack 部署后，优先从现有适配器中选择。输入预处理、推理协议、结果解析或计量语义有实际差异时，再为对应协议开发可复用适配器。

2026-11-19 当前测试环境已在同一入口、同一执行器和同一任务库验证 PP-OCRv4、Unlimited-OCR-2 NFS 与 OvisOCR3。三笔标记任务分别取得一份收据，验证产物和记录均已清理。 [三模型实机记录](../../docs/framework/DYNAMIC-CONCURRENCY-IMPLEMENTATION.md#5-开发顺序与完成条件)

| 兼容范围 | 目录 driver | 请求及计量 |
| --- | --- | --- |
| PP-OCRv4 兼容服务 | `gpustack.ocr` | 支持原同步 Chat 入口和异步任务；成功按图片计量 |
| 已固定版本的 Unlimited-OCR-2 文档服务 | `gpustack.document_ocr` | 异步 PDF/图片 artifact；成功按页计量；token 用量保持 unavailable |
| OvisOCR3 单图多模态识别 | `gpustack.ovisocr3` | 异步单张 PNG/JPEG（`artifact_id`、`image_base64` 或 `image_url`）及可选 `prompt`；支持 `max_tokens`、`temperature`、`response_format`；结果为 `text`；成功按图片计量，token 取上游返回值 |
| Qwen4 多图及结构化输出 | `gpustack.responses` | 同步 `/maas/v1/responses`，Q4_K_XL 和 NVFP4 还支持 `/maas/v1/chat/completions`。维护恢复走短文本 Responses 探针。每款独立容量池，使用 `gpustack_ready` 和 `ready_slots_per_replica: 2`，每个就绪副本两路，与引擎 `--max-running 2` 一致。 |
| 纯文本对话 | `gpustack.chat` | 同步 `/maas/v1/chat/completions`，Qwen3.5-9B FP8 还支持 `/maas/v1/responses`。成功收据记录上游 token 用量，维护恢复使用短文本探针。 |

## 接入步骤

[Responses](../../docs/api/README.md#34-responses) 与 Chat 在同一模型内共用目录条目和容量池。Qwen3.5 9B、Qwen4 Q4_K_XL 和 [Qwen4 NVFP4](../gpustack-models/models/qwen4-35b-a3b-nvfp4-5070.yaml) 分别使用独立条目。隐藏的 IQ4_XS 仅支持 Responses。各模型默认关闭思考，成功时只计输入与输出 token。

对于 `qwen3.5-9b-fp8`，以同名目录条目绑定 GPUStack 逻辑路由，登记实际发布的模型版本和执行期限。CPU/GPU 容量仍由 `gpustack_ready` 策略按实际就绪副本计额。纯文本池的全部额度用于同步请求，异步额度为零。原生路由授权和 MaaS 模型绑定均通过后才会派发。 [适配跟踪 #109](https://github.com/WTaoGitHub/cybercafe-maas/issues/109)

维护恢复使用当前生效的容量快照。模型的期望副本和就绪副本均为 0 时跳过该模型的恢复探针。期望副本大于 0 的部署仍需通过探针，包括正在启动的部署。 [恢复跟踪 #110](https://github.com/WTaoGitHub/cybercafe-maas/issues/110)

1. 在 GPUStack 验证固定部署版本、健康副本、有效路由名称及调用凭据的上游权限。用最小真实样本验证输入、返回格式和结果边界。MaaS 通过同一个配置的 GPUStack 网关访问这些路由。
2. 在候选目录的 JSON 对象中，以唯一逻辑模型名为键，登记 `driver`、`upstream_model`、`revision`、`max_runtime_s`。图片和文档可分别复用 [图片目录示例](catalog.ocr.example.json) 与 [文档目录示例](catalog.document.example.json)。多份目录由[发布工具统一合并](#publish-models)，禁止用后写覆盖先写的方式拼接。文档条目还需要模型、运行镜像摘要、后处理器和渲染 profile 四项固定值，预检环境、API 与执行器均需安装对应 PDFium 依赖。若使用已验收的 NFS 副本，先核对它仍运行这些固定版本，再将候选条目的 `upstream_model` 指向 `unlimited-ocr-2-nfs`。
3. 在 `MAAS_BINDINGS_FILE` 的对应 credential `models` 清单中显式授权逻辑名，保留 `credential_id` 对应的项目归属。核对 MaaS 本地授权与 GPUStack 路由权限。API 与执行器读取相同版本的目录及绑定，发布前用候选进程检查文件权限、JSON、版本和依赖。目录条目全量校验，文档依赖缺失也会影响读取其他模型配置。同一逻辑名的配置变更先排空依赖旧定义的任务，再发布新 `revision`。需要并行过渡时使用不同逻辑名。执行器会核对提交时保存的模型指纹，不能通过覆盖条目将排队任务改发给新路由。OvisOCR3 使用[目录示例](catalog.ovisocr3.example.json)，统一通过 `/maas/v1/tasks` 提交（支持 `artifact_id`、`image_base64`、`image_url` 及可选 `prompt` / `max_tokens` / `temperature` / `response_format`），原 `POST /maas/v1/ocr` 快捷入口和 `gpustack.ocr` 保持 PP-OCRv4 专属契约。
4. 按已验证吞吐设置容量。静态模式使用库级和项目级上限。旧 M2 通过独立库的静态上限将文档并发限制为 1，共库提高全局上限后须另行保证文档模型仍受该限制。动态模式在同一份 `MAAS_CAPACITY_POLICY_FILE` 中覆盖所有有上游的条目，填写真正的 cluster/model/route/owner ID、许可的 GPU 型号、每副本并发、池硬上限和队列上限。共享同一部署的名称归同一池。策略变化先观测，再按暂停、排空、发出匹配的新鲜预算、应用策略、探针和恢复的流程生效。细节见 [容量配置与启停](README.md#隔离环境启用动态准入)及 [Issue #60](https://github.com/WTaoGitHub/cybercafe-maas/issues/60)。
5. 通过 `GET /maas/v1/models` 核对凭据可见的对外模型名，再做一次真实推理。异步任务受理后核对 `revision`。图片检查 `/gpustack/v1/chat/completions`、异步 `/maas/v1/ocr` 或 `/maas/v1/tasks` 和图片收据；文档检查上传、异步任务、结果 artifact 与页收据。确认只生成预期的一份收据。恢复探针使用独立受控凭据，须取得目录内全部网络模型的本地和上游权限。

沿用已验证的适配器和 GPU 执行保护时，新增模型只需登记和验证实际路由、凭据、结果、计量与单副本安全并发。启用逐 GPU 隔离时，还需核对每条固定路由的网关落点。引入新的推理后端或改变终态语义时，先验证引擎级启动和结束回执，再验收该后端的双 GPU 重试、断连和额度归还。 [逐 GPU 隔离要求](INFERENCE-QUARANTINE.md#逐-gpu-隔离候选)

<a id="publish-models"></a>
## 目录发布和名称保留

同一 MaaS 服务的所有项目、集群和凭据使用同一个私有发布目录 `$ROOT`。该目录由管理员预先创建，权限 0700，文件系统需支持目录上的 `flock` 和同一文件系统内原子替换。所有发布者使用同一把锁。按 [#146 名称规则](../../docs/framework/MODEL-DETAIL.md#names) 检查全量候选，覆盖隐藏及暂未启用的名称。标准 ID 默认为逻辑键，可单独[变更对外 ID](#external-model-id)。绑定与容量策略始终填写逻辑键。

### 验收部署并生成记录

**先核对权重、量化、引擎参数和所有路由目标，再记录验收结果。** 按接入步骤用受控凭据验收真实部署。普通模型目录无法证明权重内容或检测绕过发布流程的参数变化。管理员须确认 [GPUStack 清单](../gpustack-models/README.md) 与实际运行参数相符，共享路由要核对所有引用。先选择原位替换或新增独立服务。更换权重、量化格式或上下文长度都要重新验收。

使用与候选镜像同一份代码及依赖，在仓库根目录运行[验收工具](../../scripts/maas/accept_model.py)。工具另需 PyYAML。下面以一个 Qwen4 目录项为例。`$CATALOG` 是实际候选 JSON，`$WEIGHTS` 是经核实的权重提交号或内容摘要（40 或 64 位小写十六进制）。`$VERIFIED` 指向私有目录中尚不存在的文件。`$INFERENCE_KEY_FILE` 存放有该路由权限的推理凭据，权限 0600。使用 HTTPS 源地址或回环 HTTP 隧道。

```sh
python -m scripts.maas.accept_model --name qwen4-35b-a3b-ud-q4-k-xl \
  --catalog "$CATALOG" \
  --deployment deploy/gpustack-models/models/qwen4-35b-a3b-ud-q4-k-xl.yaml \
  --weights "$WEIGHTS" --quantization q4-k-xl \
  --url "$GPUSTACK_URL" --key-file "$INFERENCE_KEY_FILE" --output "$VERIFIED"
```

- 工具用 `GET /v1/models?with_meta=true` 精确匹配路由并检查 `GET /token-auth`。生成记录只含目录项对应的摘要、已核实的可选上下文和时间。不会保存密钥、原始元数据、完整响应或实时权限，也不代替业务验收。
- 同一部署只改 MaaS 执行时限、请求大小限制或协议代码时，可沿用上一版验收结果，离线模型不必启动。首次迁移需要可对应同一部署的已核实记录。首次无验收依据的模型须先保留名称，等通过验收再进入有效目录。隐藏的已接入推理模型仍要验收。
- 改路由或 `revision` 后需要提供对应的新验收记录。工具比较权重、量化、启动参数和引擎环境的摘要及已验证的上下文，忽略副本数、放置位置和资源申报值。固定参数不符时，普通升级、退役与恢复都不能代替原位替换。验收记录及其来源由发布管理员保管，不接受客户上传的文件。

### 原位替换与独立新增

- 保留服务时，沿用原目录键、对外 ID、驱动和客户绑定。更新 `revision` 后生成新验收文件，预检和发布都追加 `--replace "$KEY" --acceptance "$VERIFIED"`。例如 P6 使用 `KEY=qwen4-35b-a3b-ud-q4-k-xl`。核对 `changes.replace` 仅列出预期服务。确认当前协议、质量、授权与容量兼容。变更上游路由时另验 GPUStack 目标权限和容量映射。工具拒绝缩短或删除已确认的上下文。
- 新增独立服务时，登记新的目录键和标准 ID，确认适配器支持该键，独立设置授权、容量并验收。预检确认 `changes.add`，发布用 `--add "$KEY"`。既有名称不能转给新键。
- 仅改变平台设置或部署标注，已验证参数不变时，沿用 `--upgrade`。工具不替换 GPUStack 部署。回退时核对并恢复对应上游版本，再按原发布摘要回退 MaaS。保留原发布目录以及历史版本的验收记录。

### 首次预检

清点实际目录、凭据绑定、容量策略、历次发布清单、历史任务与收据。先处理旧冲突，核实历史名称归属。校验只能覆盖已提供的历史记录和此后的发布。以下示例假设首次发布只有一款 Qwen4。实际操作须带齐全部现役目录和对应材料。发布目录 `$ROOT` 与候选文件分开保存。

```sh
python -m scripts.maas.publish_models preflight --root "$ROOT" \
  --catalog "$CATALOG" --acceptance "$VERIFIED" \
  --bindings "$BINDINGS" --capacity-policy "$POLICY" \
  --max-input-bytes "$MAAS_MAX_INPUT_BYTES"
```

- [发布工具](../../scripts/maas/publish_models.py)的 `--catalog`、`--acceptance`、`--bindings` 均可重复使用。验收文件只需传新增或需要重新验收的条目。动态容量传 `--capacity-policy`，静态容量省略。绑定和策略文件权限 0600 或更严格。使用旧版恢复守卫时加 `--require-recovery`。`--max-input-bytes` 默认读同名环境配置 `MAAS_MAX_INPUT_BYTES`，未设置时与 API 同为 10485760。应用和客户入口须保持已验证的请求大小配置。
- 用 `--history "$ROOT/<旧摘要>/release.json"` 导入历史版本，保持原摘要目录名。只有早期 v1 名称记录可单独传 `model-names.json`。早于注册表的退役名可经审计后用 `--retired 文件` 导入，例如 `{"old.key":{"id":"Old-ID","accept_key":true,"aliases":["Old-Lite"]}}`。首次发布后由工具自动结转。
- `preflight` 只读且不联网。核对名称归属、`changes`、目录和快照摘要，记录当前基线 `base` 和候选 `candidate`。首次基线为 `initial`。候选包括部署记录、平台代码和配置、绑定与容量策略摘要。不能在审核后省略输入或替换文件。

### 发布、切换与回退

异步模型按[任务切换流程](TASK-CUTOVER.md)冻结并排空。仅支持同步的模型应停止受理并等待在途请求结束。排空后，由 root 或 UID 10001 原样传入已预检的材料及摘要，根据 `changes` 逐个指定 `--add`、`--replace`、`--upgrade`、`--retire`、`--restore`。恢复模型时重新审核授权和容量。平台自身变化可以没有目录变更。持锁重验失败时保留现役版本，重新预检。

```sh
python -m scripts.maas.publish_models publish --root "$ROOT" \
  --catalog "$CATALOG" --acceptance "$VERIFIED" \
  --bindings "$BINDINGS" --capacity-policy "$POLICY" \
  --max-input-bytes "$MAAS_MAX_INPUT_BYTES" \
  --base "$BASE" --candidate "$CANDIDATE" --add qwen4-35b-a3b-ud-q4-k-xl
```

发布工具按候选摘要保存版本，验证后原子切换 `$ROOT/current`。`release.json` 仅留在运维侧。root 发布时三个运行文件使用组 10001 和权限 0440，UID 10001 发布时使用 0400。对照 [核心栈](control-plane/stacks/maas-core/compose.yaml)更新受控部署环境文件。

| 部署变量 | 只读挂载来源 | 容器配置 |
|---|---|---|
| `MAAS_CATALOG_PATH` | `$ROOT/current/catalog.json` | `MAAS_CATALOG_FILE` |
| `MAAS_MODEL_NAMES_PATH` | `$ROOT/current/model-names.json` | `MAAS_MODEL_NAMES_FILE` |
| `MAAS_MODEL_CAPABILITIES_PATH` | `$ROOT/current/model-capabilities.json` | API 的 `MAAS_MODEL_CAPABILITIES_FILE` |

API 校验快照摘要、名称、目录、协议文件和生效配置后一次性加载，后续查询只读内存中的扩展信息。所有目录消费者都要挂载同一版本的目录和名称记录，包括日报。按[单文件挂载要求](control-plane/stacks/maas-core/README.md)同批重建受影响角色，检查各自读取的摘要。工具不替换容器、授权文件或容量策略。用发布后实际凭据对照列表和详情，验证撤权、推理、用量及恢复流程。详情请求不应出现 `with_meta=true`。

回退时使用目标版本的代码、有效配置和容量策略，核对当前绑定，不恢复已撤销权限。用 `--rollback "$OLD_CANDIDATE"` 替代所有 `--catalog`、`--acceptance` 和单项变更参数，按本次回退预检的 `--base` 与 `--candidate` 发布。按原摘要恢复目标版本的快照，核对平台代码和生效配置。旧快照可能缺少后续才确认的上下文长度，回退不会抹掉已验收的参数。新发布版本保留期间签发的名称和部署历史。禁止手工切换指针或单独覆盖快照。回到不支持快照的旧版服务时，先关闭详情入口，保留完整发布历史供下次迁移。

<a id="external-model-id"></a>
### 仅变更对外 ID

在 [model_id_mappings.json](../../maas_platform/model_id_mappings.json) 中以 [model_ids.py](../../maas_platform/model_ids.py) 已声明的内部 ID 为键，每项填写一个对外 ID。使用扁平 JSON 对象，无需配置别名。未配置的模型沿用已有规则。请求区分大小写，名称冲突检查忽略大小写。新名称不得占用其他模型的现役、隐藏或历史名称。

下例列出现役目录的映射。仅预留名称不会将模型加入 MaaS 目录。

```json
{
  "qwen4-35b-a3b-ud-q4-k-xl": "Qwen4-35B-A3B-Lite-EDL",
  "qwen4-35b-a3b-nvfp4-5070": "Qwen4-35B-A3B-NVFP4-EDL",
  "qwen3.5-9b-fp8": "Qwen3.5-9B-FP8-POA"
}
```

1. 保持目录键、`revision`、GPUStack 路由、绑定与容量策略不变。同步更新[客户示例](../../docs/api/README.md#qwen-模型-id)并[生成和校验 OpenAPI](../../docs/api/OPENAPI.md#生成和校验)。切换前核对所有调用方实际发给 MaaS 的名称，特别是 KC 区域节点的 `origin_model_name`。若仍在转发旧名，先与维护方协调切换，避免改名后返回 404。此前的旧输入名 `Qwen4-35B-A3B-Lite` 从活动名称中移除，随原发布记录保留占位。
2. 映射打入候选镜像，进程启动时读取。按上文用同版代码对完整目录执行 `preflight`，核对名称和新快照。部署未变时可复用验收记录，省略 `--acceptance`。若 `changes.upgrade` 仅含 Q4_K_XL 和 9B 两个键，发布命令将首次示例的 `--add` 一项替换为 `--upgrade qwen4-35b-a3b-ud-q4-k-xl --upgrade qwen3.5-9b-fp8`，其余材料与本次预检一致。
3. 同批切换 API、执行器、容量观察器、日报等所有目录使用方的镜像、目录和名称记录，API 同步加载配套快照。回退按上文使用目标镜像内的映射和对应快照，保留新增名称的历史归属。
4. 分别用内部和对外 ID 验证详情、Chat、Responses、用量筛选。列表、详情、推理响应（含流式）和历史收据都应显示当前对外 ID，`revision` 不变。核对日报与派发限制的模型维度，部署名和池名保持原值。

### 设置同步生成时限

在模型目录中按模型配置。以下为 [Qwen4](../gpustack-models/models/qwen4-35b-a3b-ud-q4-k-xl.yaml) 的配置片段，短文本模型可参考 [9B](../gpustack-models/models/qwen3.5-9b-fp8.yaml)。

```yaml
max_runtime_s: 300
streaming:
  first_output_timeout_s: 120
  idle_timeout_s: 120
```

- `max_runtime_s` 同时约束 Chat 和 Responses 的流式、非流式执行。`streaming` 只允许配置在支持流式生成的模型下，两项必填，均为不超过总时限的正整数秒。长文本要考虑完整输出所需时间，多图模型还要为图片处理预留首次输出时间。参见[计时与重试规则](../../docs/api/README.md#生成模型同步超时)。
- 未迁移目录保持同步上限 `min(max_runtime_s, 120)`，不启用分段时限。异步单次执行预算和任务总期限沿用原规则。单独调整 MaaS 时间预算可复用既有部署验收记录。用新版代码对完整目录预检，按 `changes.upgrade` 指明升级的逻辑键，重建能力快照。平台签名发生变化，旧快照不能与新版服务混用。回退时一并恢复服务和发布目录。
- 同步等待名额的时间单独计算，`MAAS_SYNC_SLOT_WAIT_SECONDS` 默认 3 秒。`MAAS_SYNC_CONNECT_TIMEOUT_SECONDS` 默认 5 秒，计入执行时限。连接时限内未建立连接且确认未发出请求才允许重试。已派发后结果不明，记录 `UNKNOWN`，先核对请求 ID 与收据。超时日志中的 `phase` 区分连接、首次输出、停顿和总时限。
- 上调总时限前核对整条链路。当前 [Nginx 入口](edge.nginx.conf) 仅为 `/maas/v1/chat/completions` 和 `/maas/v1/responses` 设置 `proxy_read_timeout 330s`，给 300 秒的非流式执行留出 30 秒余量。它约束连续两次读取之间的等待，不能替代 MaaS 的总时限。新增更慢模型时先核对 GPUStack 代理、入口和客户端时限，再切换目录。

## 隔离验证

以下测试使用仓库的真实 API、两个适配器、PDF 渲染、执行器、PostgreSQL 及文件存储。GPUStack 请求和容量观察值来自固定测试样本。只指向可销毁的 `_test` 库，测试夹具会重建其 schema。

```sh
MAAS_TEST_DATABASE_URL='<独立 PostgreSQL 测试库 URL>' \
  python -m pytest tests/maas/test_model_onboarding_integration.py -q
```

用同一 API 和执行器验证 `ocr.default` 同步/异步与图片收据、`document.unlimited-ocr-2` 两页 PDF 异步、下载和页收据。只调整目录和权限，新增复用 `gpustack.ocr` 的 `ocr.config-test`，核对新路由、同步/异步和未获授权时的拒绝。动态试验为三个模型配置池，检查文档单槽和全局同步/异步共享上限。局部隔离候选另模拟文档上游返回不确定结果，验证其他模型的派发、历史读取、证据确认后的恢复和无重放。

同一测试库可用 `python -m pytest tests/maas/test_ovis_ocr_integration.py -q` 验证 OvisOCR3 的纯文本结果、一次计量，以及截断响应进入结果失败并保留已确认的后端终态。

2026-11-18 使用 PostgreSQL 16.16 验证了以上三个场景。包含目录、原同步和异步链路、计量、文档及容量的相关回归为 **147 通过、1 跳过**。广泛回归排除会残留 OCR mock 的旧 HTTP 实验后为 900 通过、2 跳过、5 失败。余下失败来自旧 `/ocr` 压测调用和网络边界断言。分别见 [HTTP 实验 #63](https://github.com/WTaoGitHub/cybercafe-maas/issues/63)、[入口命名 #25](https://github.com/WTaoGitHub/cybercafe-maas/issues/25) 和 [网络边界 #55](https://github.com/WTaoGitHub/cybercafe-maas/issues/55)。

## 2026-11-18 迁移前的事项

迁移前 `ocr.default` 由原 API 写入 `maas`，文档试点写入 `maas_document_m2`。当时的方案是先验证数据库和 artifact 备份的一致性，再选择 `maas` 作为共同任务库。以下是迁移验收使用的检查项。

| 事项 | 建议与验收 |
| --- | --- |
| 历史任务、文件和用量 | 初期保留文档试点的历史查询、下载及用量入口，关闭该入口上的新上传和任务派发。沿用原 project、凭据绑定、artifact 文件及 TTL，核对历史成功、失败、过期、跨项目不可见。若以后合并历史，先检查 `(project, idempotency_key)` 冲突、任务和 artifact 引用、收据来源唯一性及文件摘要，保留原 ID 和期限。 |
| 入口与幂等过渡 | 新任务使用统一入口，明确通知旧文档入口上的已受理任务继续在原入口查询。切换前冻结新提交并排空，核对已上传未提交的 artifact、队列、在途及客户端重试窗口。两个库各自去重，旧请求不得因为切换而跨库重放。同一路径若必须服务新旧任务，需要经验证的历史归属路由和去重方案。 |
| 故障影响范围 | 当前线上版本的 `UNKNOWN` 会阻止同库继续派发。共库候选已增加按逻辑模型、原上游路由和已绑定部署池的局部隔离，原派发的确认证据可自动解封。正式采用前需验收旧在途记录、共同容量和部署回退。详见[局部隔离规则](INFERENCE-QUARANTINE.md)。 |
| 容量与回退 | 用混合负载验收共用 GPU 的确切布局、短图延迟和文档并发上限。观察动态策略或用经批准的保守静态预算验证。正式切换及回退都先冻结新提交、排空在途、核对两端账本；回退恢复入口与版本，并保留切换后已写入的任务、文件和收据供原位置查询。 |

后续已完成[真实 GPU 共库联调](../../results/maas-unified-live-20261118/REPORT.md)、[代理及下游重试验证](../../results/maas-cutover-edge-20261118/REPORT.md)和[统一业务入口切换](../../results/maas-cutover-apply-20261118/REPORT.md#统一业务入口)。
