# E16：OCR成功图片与token用量交付

> **2026-12-23**　[跨模型用量设计](USAGE-METERING.md#4-可选请求号关联)首版拟按可选的 `X-Request-ID` 查询同步 OCR 的计量状态与收据，尚未发布。暂缓异步关联。标准任务和快捷 OCR 保留原有幂等规则，按任务 ID 查询用量的接口保留。当前[用量列表](../api/README.md#用量列表分页与对账)按时间检索，并发写入时可能[漏读迟提交的记录](https://github.com/WTaoGitHub/cybercafe-maas/issues/105#issuecomment-7652113796)。按重叠时段复查并按收据 ID 去重，未匹配的调用单独核实。

> **2026-12-08 用量接口收敛**。原 `GET /maas/v1/usage/{ident}` 重命名为 `GET /maas/v1/usages/{ident}`，新增时间范围与游标分页列表 `GET /maas/v1/usages`（支持 `start_time`、`end_time`、`source_type`、`model`、`limit`、`cursor`），补齐同步响应丢失 `X-Usage-ID` 后的对账能力；同时移除 `GET /maas/v1/usages/{ident}` 与 `GET /maas/v1/tasks/{ident}/usage` 上的 `usage_type` 筛选，保留在 `GET /maas/v1/tasks/{ident}`。[Issue #105](https://github.com/WTaoGitHub/cybercafe-maas/issues/105)

> **2026-12-07 结果格式更新**。新生成的异步结果文件移除固定任务计数 `usage`，OCR 用量通过 `metering` 收据交付。历史结果文件按原始内容下载。任务详情的用量和独立收据接口沿用现有契约。下文记录首阶段行为。[Issue #101](https://github.com/WTaoGitHub/cybercafe-maas/issues/101)

> **2026-11-02当前已发布ocr-metering-r2**：规范字段image_base64/image_url、旧别名兼容、异步远程URL及E16两个计量查询均已完成真实验收。4异步+3同步成功，7条唯一收据；当前tokens实际null/unavailable，不能按tokens实际收费。generation488、监控健康、UNKNOWN=0，8副本profile保持，无VM/worker/Docker引擎重启。OpenAPI已内嵌真实脱敏响应；以下待部署状态为历史。[发布报告](../../results/maas-ocr-release-20261102/REPORT.md)。


> **2026-11-02 E16计量首阶段代码完成/待部署**：新增成功图片收据、真实上游token通道及两个查询；79本地/129隔离通过（1旧条件跳过），补充后专项15通过。当前PP-OCRv4无真实token报告，返回null/unavailable，不能据此实际按token收费。迁移/入口/应用均未发布，现网仍9个操作。[报告](../../results/maas-ocr-metering-20261102/REPORT.md)。


2026-11-02，用户要求新增增强并着手首阶段。商业价格、余额、订单、最终用户及收费归下游；MaaS交付一次成功的可核对用量事实。

首阶段：当前单图OCR成功图片数=1，独立持久计量ID、model/revision、成功时间、任务/同步来源；与成功事件同事务提交。保留异步结果原usage={unit:task,quantity:1}，增量添加metering；同步原body不变，用X-Usage-ID返回查询凭据（仍需Bearer授权）。新GET /maas/v1/usage/{ident}查询已知计量ID；GET /maas/v1/tasks/{ident}/usage按已知任务查询，跨project不可见。不新增公开列表或价格/收费接口。结果文件过期不删除用量记录；首版不自动清理计量账本，生产长期保留策略需后续另定。

单图 token 模式使用获批准上游 Chat 响应的 `usage.prompt_tokens` 和 `completion_tokens`。两项必须是有效的非负整数。上游给出 `total_tokens` 时，须等于两项之和。有效时返回 `status=available` 和 `source=upstream_reported`，真实报告的 0 可写入收据。缺失或无效时，两个值均为 `null`，同时说明不可用原因。成功图片数独立记录。当前 PP-OCRv4 未报告 token。

Unlimited-OCR-2 文档收据在 OCR 完整性检查通过后读取上游 `usage.document_tokens`，使用该对象内成对的 `input_tokens` 和 `output_tokens`。上游已经完成整份用量核对，MaaS 按原有成功事务写入页数和收据。缺上游用量对象或统一字段返回 `UPSTREAM_USAGE_ABSENT`，对象或成员无效返回 `UPSTREAM_USAGE_INVALID`。两种情况均保留成功页数及 OCR 结果。2026-12-07 正式开放统一 token 收据。字符、base64 及像素均不用于估算 token。 [文档收据](../../deploy/maas/DOCUMENT-OCR.md)

同步HTTP重发仍可能成为新推理和新用量，不宣称持久幂等（E4未实现）。任务幂等重用/反复下载不新建用量；失败、取消、UNKNOWN和内部恢复探针不产成功计量。历史成功任务不按新语义追溯补账，无新记录返回404/USAGE_NOT_AVAILABLE，不把未知token或旧事件推算成新账单。

新增数据库迁移、API/白名单、OpenAPI及文档/测试，仅本地/独立数据库验收，不自动发布现网。测试涵盖唯一提交、失败/取消/UNKNOWN/probe排除、零token与无效token、跨项目、文件过期后查询、同步/异步回归及迁移历史边界。后续多图/PDF页数与音视频单位跟随E14/E10/E15，按需扩展。

## 首阶段接口约定

- `GET /maas/v1/usage/{ident}`：凭已知usage ID查询；`GET /maas/v1/tasks/{ident}/usage`：按已知task ID查询，不必下载结果。均需Bearer、按project隔离、200为最终收据、404为没有该项目可见最终记录，响应no-store。
- 异步结果增量metering与查询返回相同收据；原usage任务计量结构不变。同步/ocr、/v1/ocr、Chat不改变原响应体，仅合法单图片OCR成功增加X-Usage-ID。跨域如以后开放CORS，应评估暴露该响应头；本次不改CORS。
- 收据含id/status=final/source_type/source_id/model/revision/successful_images=1/tokens/recorded_at。recorded_at为构建收据时间，不是精确提交时间、GPU时长或计费金额。空文字的成功图片也计1张。
- 当前旧Chat透传可能对任意JSON返回200；只有受支持单图请求与可验证OCR lines输出才创建新收据，不用HTTP200直接推断成功图片。未满足条件时保持旧body/status但无X-Usage-ID，也无新账本；下游不能凭此推算新收费。既有旧计量事件语义不追溯修改。
- 账本无自动TTL，不随输入/结果文件清理；新表位于原MaaS数据库，不另建服务或数据库。需纳入备份、容量与保留政策。价格、收费是否同时采用图片/token由下游决定，避免同一业务重复收费。
- 新表迁移006不回填历史；旧任务即便SUCCEEDED也可能无新收据。回退旧应用可保留新表及已提交用量，不自动DROP或改历史。现网发布/真实GPU与数据库迁移验收另行安排。

## 多输入计量与下游职责补充（2026-11-02用户决定）

- 将来支持单task多张图片时，successful_images按对外逻辑图片输入的成功数量统计，可大于1；不是GPU调用次数、OCR检测框或文字切片数。当前实现/schema仍固定1，本次不改代码或部署。
- PDF单独规划successful_pages，按实际成功处理的逻辑页面计量，不混入successful_images；PDF页转图片属于内部处理，不同时作为上传图片数量重复计量。字段、页范围及schema在PDF能力实现时冻结，当前不返回虚构页数。
- 内部重试、方向修正、缩放、切图、分块及重复中间推理不增加对外成功图片/页数。同一业务输出的内部工作量不能冒充多张成功输入；不同独立task的成功仍保留各自收据，不按图片内容做跨任务全局去重。
- 部分成功的业务定义、批次聚合与收费规则由下游负责，本系统不新增PARTIAL_SUCCESS等任务状态，不建设部分成功收费或单独部分成功收据。本系统保持既有单task状态及已确认成功用量；下游可用多个独立task的最终结果组织业务批次。未来多图task的执行/输出契约另行冻结，不因本条自动引入部分成功语义或改现有失败处理。

以上更新关联E16计量、E10 PDF、E14契约及E2业务边界，不另建重复任务、不改变当前接口或价格策略。

## 多图任务成功判定（2026-11-02用户明确）

未来一个task处理多张图片时，仅全部图片成功才将该task标为SUCCEEDED；任一图片未成功（含部分已处理成功）则任务按FAILED处理，不新增PARTIAL_SUCCESS状态。该规则是任务执行契约，不等于磁盘写入或远端GPU执行可事务回滚；已完成的内部工作不能被描述为未发生。

沿用当前E16口径：只有最终SUCCEEDED产生成功计量收据；FAILED多图任务不按内部已完成的图片数生成部分成功收据，不因内部重试/缩放/切图重复计量。全部成功时successful_images应为请求中实际处理的逻辑图片条目数，具体多图schema与实现仍待开发。下游业务批次如需自行组合部分成功或收费，宜关联多个独立task，不改变本系统单task判定。

本条收敛此前“未来执行契约另行冻结”的多图成功条件；取消/超时/UNKNOWN继续遵守既有安全规则，不因多图失败自动重放或认定远端已停止。部分产物的保留/可访问性/清理与重试方式在未来多图设计中单独明确，不在本次虚构已实现能力。当前单图接口、计量、部署均不变。
