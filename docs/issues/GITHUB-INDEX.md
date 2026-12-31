# GitHub Issue 索引

2026-10-29已将现有增强计划与未关闭问题登记到私有仓库 [WTaoGitHub/cybercafe-maas](https://github.com/WTaoGitHub/cybercafe-maas/issues)。首次登记20项（19开放、E6关闭）；E3基础试点曾按completed关闭#4，随后用户追加E3-TUNE参数组合调优，复用并重新打开#4，随后新增文件清理扫描/锁竞争Issue #21，2026-10-30再登记E13/#22，目前共22项（21 OPEN、1 CLOSED）。原基础验收有效，GW/#1保持开放观察。

Issue正文包含当前状态、既有优先级/排期、待办、验收条件及固定提交的源文档链接；不将历史待办误当最新状态。GitHub记录不改变现网、不授权复测，也不更改既定排期。

| 计划/问题编号 | GitHub Issue | 跟踪状态 |
|---|---|---|
| GW-20261028-001 | [#1 [GW-20261028-001] 副本重建后GPUStack原生网关首次OCR请求503](https://github.com/WTaoGitHub/cybercafe-maas/issues/1) | OPEN（原始代理连接失败继续观察，[与 OvisOCR3 冷启动故障分开跟踪](../../results/ovisocr3/20261218-cold-start/REPORT.md)） |
| OVIS-INC-004 | [#147 OvisOCR3 过早就绪导致首请求 503](https://github.com/WTaoGitHub/cybercafe-maas/issues/147) | CLOSED（清单和测试环境均启用 `/health`，[现役模型冷启动和重建首调用均通过](../../results/ovisocr3/20261218-cold-start/REPORT.md#live-fix)） |
| PPOCR-INC-001 | [#148 PP-OCRv4 缺少启动健康检查](https://github.com/WTaoGitHub/cybercafe-maas/issues/148) | CLOSED（现役后端与清单启用 `/health`，已校验自定义后端和模型覆盖，[同步与异步验收通过](../../results/pp-ocrv4/20261218-cold-start/REPORT.md)） |
| CAPACITY-INC-012 | [#149 就绪变化后额度刷新延迟导致首次同步调用 503](https://github.com/WTaoGitHub/cybercafe-maas/issues/149) | CLOSED（模型变化立即触发完整重读，[两阶段实测](../../results/pp-ocrv4/20261218-cold-start/REPORT.md#两阶段实测) · [客户重试规则](../api/README.md#同步推理的-429-和-503)） |
| API-INC-001 | [#150 客户 API 的 503 SERVICE_UNAVAILABLE 禁止自动重发](https://github.com/WTaoGitHub/cybercafe-maas/issues/150) | OPEN（[客户错误处理](../api/README.md#错误格式与处理) · [离线回归](../../tests/maas/test_openapi_examples.py)） |
| API-INC-002 | [#151 Qwen4 Chat 申请 30,960 个输出 token 被拒绝](https://github.com/WTaoGitHub/cybercafe-maas/issues/151) | OPEN（[现役发布与客户入口验收](../../results/qwen4-output-20261222/LIVE.md)通过，待下游确认） |
| API-INC-003 | [#155 Qwen4 公网非流式长输出约 30 秒返回 502，MaaS 仍在推理](https://github.com/WTaoGitHub/cybercafe-maas/issues/155) | OPEN（[KC 统一入口和区域入口超时实测](../../results/qwen4-output-20261222/KC.md)，待下游核对转发、超时与计量） |
| API-INC-004 | [#167 Qwen4 NVFP4 公网 Chat 和 Responses 均返回 404](https://github.com/WTaoGitHub/cybercafe-maas/issues/167) | OPEN（[MaaS 私网已验收](../framework/MODEL-DETAIL.md#nvfp4-g48-s3)。12 月 31 日用原测试凭据和公网 ID `Qwen4-35B-A3B-NVFP4-EDL` 复测统一入口，Chat 和 Responses 的流式、非流式单路请求均首次成功。两台 KC 节点均收到转发，四笔用量与 MaaS 一致。未复现前一天的 404。[公网 150 窗](../../results/qwen4-video-20261214/NVFP4-5070-G48-S3-PUBLIC.md)结构全部通过，目标权重零回读，含预热 164 笔用量与 MaaS 一致） |
| API-INC-005 | [#170 公网 48K 超限时 Chat 返回 502，Responses 流内报错](https://github.com/WTaoGitHub/cybercafe-maas/issues/170) | OPEN（[双路多图与边界验收](../../results/qwen4-video-20261214/ADA-4080S-P6-LIVE.md#公网-48k-与双路计量验收)中两次超限均无收据，KC 节点记录免扣，待下游核对错误映射） |
| Q4CHAT-INC-001 | [#152 Qwen4 两次读图超过引擎可借用显存](https://github.com/WTaoGitHub/cybercafe-maas/issues/152) | CLOSED（[原图和缩小图对照](https://github.com/WTaoGitHub/cybercafe-maas/issues/152#issuecomment-7837162352) · [MaaS 单张 600 万像素限制](../api/MULTIMODAL.md#限制与错误) · [准生产验收](https://github.com/WTaoGitHub/cybercafe-maas/issues/152#issuecomment-7900354310)） |
| Q4CHAT-INC-003 | [#165 Lite-EDL 306 窗中 135 窗缺英文描述](https://github.com/WTaoGitHub/cybercafe-maas/issues/165) | OPEN（[R1 公网对照](../../results/responses-20261215/R1-20261228.md)复现 4 次整窗缺英文，增加 text.format 后 4 次均有英文，待核对分段覆盖。[结构诊断](../../results/responses-20261215/STRUCTURE-TRACE-20261228.md) · [2048 双入口](../../results/responses-20261215/CHAT-2048-20261228.md) · [去掉 Chat 格式约束](../../results/responses-20261215/CHAT-NO-FORMAT-20261228.md)） |
| E1 | [#2 [E1] 逐 worker 排空与突发故障隔离](https://github.com/WTaoGitHub/cybercafe-maas/issues/2) | OPEN |
| E2 | [#3 [E2] 批次处理与结果打包服务](https://github.com/WTaoGitHub/cybercafe-maas/issues/3) | OPEN |
| E3 | [#4 [E3] 完成多执行器并发、显存预算与容量验收](https://github.com/WTaoGitHub/cybercafe-maas/issues/4) | OPEN（基础试点通过，TUNE停于T4选型） |
| E4 | [#5 [E4] 同步持久幂等与原结果复用](https://github.com/WTaoGitHub/cybercafe-maas/issues/5) | OPEN |
| E5 | [#6 [E5] 克隆自动接入收尾与异常矩阵](https://github.com/WTaoGitHub/cybercafe-maas/issues/6) | OPEN |
| 无盘 worker 标签 | [#160 集群 2 受管无盘 worker 自动维护 GPU 硬件标签](https://github.com/WTaoGitHub/cybercafe-maas/issues/160) | CLOSED（[注册插件 0.5.0 现役验收](../../plugins/gpustack-worker-enrollment/README.md)，5 台在线节点均自动补齐，5 号离线） |
| 母版驱动迁移 | [#157 无盘 worker 母版迁移到 NVIDIA 620 Open 并逐卡验收](https://github.com/WTaoGitHub/cybercafe-maas/issues/157) | OPEN（[方案与模拟结果](../../deploy/bootstrap/clone/NVIDIA-620-OPEN.md)，待实装验收） |
| 无盘内核维护 | [#158 在独立克隆验证新内核、无盘根设备与 620 Open](https://github.com/WTaoGitHub/cybercafe-maas/issues/158) | OPEN（[独立验证范围](../../deploy/bootstrap/clone/NVIDIA-620-OPEN.md#6-后续内核维护)） |
| E6 | [#7 [E6] 退役自建 collector（已完成归档）](https://github.com/WTaoGitHub/cybercafe-maas/issues/7) | CLOSED |
| E7 | [#8 [E7] GPUStack 1000 worker 部署策略与规模验证](https://github.com/WTaoGitHub/cybercafe-maas/issues/8) | OPEN |
| E8 | [#9 [E8] GPUStack v2.3.1 适配和升级验证](https://github.com/WTaoGitHub/cybercafe-maas/issues/9) | OPEN |
| GPUStack v2.3.2 | [#168 GPUStack v2.3.1 → v2.3.2 升级讨论与验证计划](https://github.com/WTaoGitHub/cybercafe-maas/issues/168) | OPEN（待讨论升级条件、隔离验证和回退方案，尚未排期。v2.3.1 验收继续由 #9 跟踪） |
| BOOTSTRAP-INC-003 | [#163 GPUStack 2.3.1 的 0711 数据目录导致无盘引导无法确认注册](https://github.com/WTaoGitHub/cybercafe-maas/issues/163) | OPEN（第 1 次处理，原地升级现场已恢复，独立克隆自动验收待执行） |
| E9 | [#10 [E9] 生产组件编排优化和 MaaS 入口收敛](https://github.com/WTaoGitHub/cybercafe-maas/issues/10) | OPEN（2026-12-03 [第 6 批退役与验收完成](../../results/maas-control-plane-batch6-20261203/REPORT.md)，14 个现役容器，worker 56 接入待 E9-INC-001） |
| E10 | [#11 [E10] OCR选型、PDF文档解析与大图片优化](https://github.com/WTaoGitHub/cybercafe-maas/issues/11) | OPEN |
| E11 | [#12 [E11] CPU OCR 纳入 GPUStack 统一管理](https://github.com/WTaoGitHub/cybercafe-maas/issues/12) | OPEN |
| E12 | [#13 [E12] KubeEdge 多网吧边缘管理候选调研](https://github.com/WTaoGitHub/cybercafe-maas/issues/13) | OPEN |
| E5.F1 | [#14 [E5.F1] 配置服务稳定寻址及控制端迁移](https://github.com/WTaoGitHub/cybercafe-maas/issues/14) | OPEN |
| E5.F2 | [#15 [E5.F2] 凭证管理与自动分发增强](https://github.com/WTaoGitHub/cybercafe-maas/issues/15) | OPEN |
| E5.F3 | [#16 [E5.F3] GPU资源、VM和原生worker关联](https://github.com/WTaoGitHub/cybercafe-maas/issues/16) | OPEN |
| E5.F4 | [#17 [E5.F4] 清理旧业务凭据与残留](https://github.com/WTaoGitHub/cybercafe-maas/issues/17) | OPEN |
| E5.F5 | [#18 [E5.F5] 按节点角色实施worker启动保护](https://github.com/WTaoGitHub/cybercafe-maas/issues/18) | OPEN |
| AUTH | [#19 [AUTH] MaaS服务身份与GPUStack内部凭据解耦](https://github.com/WTaoGitHub/cybercafe-maas/issues/19) | OPEN |
| E5.NET | [#20 [E5.NET] 母版网络隔离补丁的新快照继承与首启验收](https://github.com/WTaoGitHub/cybercafe-maas/issues/20) | OPEN |
| E3-GC | [#21 Bound orphan GC scan work and reduce shared artifact lifecycle lock contention](https://github.com/WTaoGitHub/cybercafe-maas/issues/21) | OPEN（修复已上线，新profile容量影响待确认） |
| E13 | [#22 [E13] 任务查询返回输入与结果文件的生命周期状态](https://github.com/WTaoGitHub/cybercafe-maas/issues/22) | OPEN（已实现，本地 PostgreSQL 验证通过） |
| 模型能力接口退役 | [#104 移除已弃用的 MaaS 模型能力查询接口](https://github.com/WTaoGitHub/cybercafe-maas/issues/104) | CLOSED（2026-12-08 随 `usages-6a2f4c4e` 现网发布验收通过） |
| E16-USAGES | [#105 [E16] 用量端点收敛为 /maas/v1/usages 并新增时间范围游标分页列表](https://github.com/WTaoGitHub/cybercafe-maas/issues/105) | CLOSED（2026-12-08 `usages-6a2f4c4e` 现网发布与客户入口验收通过） |
| Qwen3.5-9B 5070 | [#173 FP8 与 NVFP4 单卡部署和并发对照](https://github.com/WTaoGitHub/cybercafe-maas/issues/173) | CLOSED（[满上下文同时生成上限分别为 5 路和 32 路](../../results/qwen35-5070-20261231/README.md)，独立鉴权路由已保留） |
| Qwen3.5 工单准确率 | [#175 三款单卡部署的同题对照](https://github.com/WTaoGitHub/cybercafe-maas/issues/175) | CLOSED（[200 张中文合成工单与 32 张英文摘录工单](../../results/qwen35-5070-20261231/ACCURACY.md)，附逐题复测） |
| QWEN-INC-003 | [#174 nyamkhuu FP8 使用 FlashInfer 注意力预热时显存不足](https://github.com/WTaoGitHub/cybercafe-maas/issues/174) | CLOSED（[切换到 Triton 注意力和固定缓存后通过](../../results/qwen35-5070-20261231/README.md#首次启动与调整)） |
| 同步文本 Chat | [#109 将 Qwen3.5-9B FP8 接入 MaaS 同步 Chat 接口](https://github.com/WTaoGitHub/cybercafe-maas/issues/109) | CLOSED（2026-12-09 现役纯文本推理和 token 用量验收通过，仅向运维试点开放） |
| 维护恢复探针 | [#110 维护恢复时跳过 GPUStack 明确停用的模型](https://github.com/WTaoGitHub/cybercafe-maas/issues/110) | CLOSED（2026-12-09 在三个 OCR 停用、Qwen 就绪的状态下通过现役恢复验收） |
| 流式文本 Chat | [#111 为 MaaS Qwen3.5-9B FP8 Chat 增加流式响应](https://github.com/WTaoGitHub/cybercafe-maas/issues/111) | CLOSED（2026-12-09 现役客户代理逐段转发、结束标记及 token 用量验收通过） |
| Qwen 文本 Chat 输出下限 | [#119 支持可选 min_tokens](https://github.com/WTaoGitHub/cybercafe-maas/issues/119) | 验收覆盖流式、非流式请求，公网转发与实际输出用量。 |
| Tela FL2VA | [#112 在 GPUStack 测试环境部署 Tela MiniMax H3 FL2VA W4A8](https://github.com/WTaoGitHub/cybercafe-maas/issues/112) | CLOSED（2026-12-10 AnyFlow 四步首帧、首尾帧和 Pika FL2VA 六步独立 authed 部署均通过验收，已复测 15 秒洗衣机案例并清理作业） |
| 公网文本 Chat 压测 | [#114 32 并发变长负载](https://github.com/WTaoGitHub/cybercafe-maas/issues/114) | 已实测（120 秒正式窗口，336 条全程请求全部成功） |
| TELAH3-INC-001 | [#159 Tela v0.5.26 Pika 六步在 20 GiB 主机预算下拒绝 360 帧生成](https://github.com/WTaoGitHub/cybercafe-maas/issues/159) | CLOSED（第 1 次处理，FL2VA Pika 改为 24 GiB，15 秒复测通过） |
| TELAH3-INC-002 | [#162 GPUStack 双副本下 Tela 已完成视频的查询与删除间歇返回 404](https://github.com/WTaoGitHub/cybercafe-maas/issues/162) | OPEN（第 1 次处理，[两台 v2.3.1 复测仍有 404](https://github.com/WTaoGitHub/cybercafe-maas/issues/162#issuecomment-8027378975)，保留手动设置的双副本，作业路由待排查） |
| Tela Ref2VA | [#115 通过 GPUStack 部署 Tela H3 Ref2VA W4A8 + AnyFlow 2.0 四步](https://github.com/WTaoGitHub/cybercafe-maas/issues/115) | CLOSED（2026-12-10 单卡独立 authed 部署通过图像和视频双参考验收，作业与临时密钥已清理） |
| Tela Ref2VA Pika | [#118 在 GPUStack 部署 MiniMax H3 Ref2VA W4A8 + Pika H3 Flex 六步](https://github.com/WTaoGitHub/cybercafe-maas/issues/118) | CLOSED（2026-12-11 AnyFlow 四步缩至零实例，Pika 六步单卡 authed 路由通过图像和视频双参考验收） |
| MaaS 任务库 | [#123 连续切库遗漏历史幂等键](https://github.com/WTaoGitHub/cybercafe-maas/issues/123) | CLOSED（2026-12-17 [单套 MaaS](../../deploy/maas/MODEL-ONBOARDING.md#长期架构决策) 已在主分支[分两阶段退役跨库工具与历史键](../../deploy/maas/TASK-CUTOVER.md#跨库功能退役与回退)，[本地验收](https://github.com/WTaoGitHub/cybercafe-maas/issues/123#issuecomment-7801987317)通过，[测试环境两阶段部署与 Qwen 验收](https://github.com/WTaoGitHub/cybercafe-maas/issues/123#issuecomment-7802342457)完成，回退版本为 `6ac48f82`） |
| 模型部署归档 | [#129 归档已部署模型并按清单在新环境创建 GPUStack 服务](https://github.com/WTaoGitHub/cybercafe-maas/issues/129#issuecomment-7686670208) | OPEN（[13 个部署、7 个后端及通用入口](../../deploy/gpustack-models/README.md)，新环境实机验收待执行） |
| SGLang H3 | [#133 经 GPUStack 验证 SGLang Diffusion FL2VA 和 Pika 六步](https://github.com/WTaoGitHub/cybercafe-maas/issues/133) | OPEN（先验证纯 W4A8 基模） |
| H3W4-INC-001 | [#135 加载 FL2VA ConvRot W4A8 时节点中断心跳](https://github.com/WTaoGitHub/cybercafe-maas/issues/135) | OPEN（[第 1 次处理及采样](../../tests/deploy/sglang_h3/README.md)，未生成视频） |
| MaaS Responses | [#136 两款 Qwen4 多图与结构化输出及 Qwen3.5-9B 文本推理](https://github.com/WTaoGitHub/cybercafe-maas/issues/136) | OPEN（[原生预检 42/42 通过](../../results/responses-20261215/README.md)，[三款模型已向原试点凭据发布，Qwen4 每就绪实例两路](../../results/responses-20261215/MAAS.md)，[Q4_K_XL 计数对照](../../results/responses-20261215/COUNTING.md)，[接入计划](../framework/RESPONSES-API-PLAN.md)） |
| E14 URL 文件异步下载 | [#137 先返回任务 ID 再独立准备推理输入](https://github.com/WTaoGitHub/cybercafe-maas/issues/137) | OPEN（[详细设计与验收](../framework/ASYNC-URL-DOWNLOAD.md)，后续版本，未排期、未实施） |
| 客户 API 文档 | [#138 按调用方式分组整理 MaaS 客户 API 文档](https://github.com/WTaoGitHub/cybercafe-maas/issues/138) | [六款模型共用五组指南](../api/README.md)，保留[统一 OpenAPI 规范](../api/OPENAPI.md) |
| Qwen4 公网结构化输出 | [#144 公网 Chat 拒绝 JSON Schema 与代码围栏](https://github.com/WTaoGitHub/cybercafe-maas/issues/144) | OPEN（[第三方 EvalScope 复测](../../results/responses-20261215/FORMAT-TRACE-20261228.md#evalscope-live)前 60 条业务请求中 53 条命中围栏，MaaS 入站均无格式约束，待核对客户端发包） |
| Qwen4 原生 Chat | [#139 为 Q4_K_XL 开放 MaaS Chat Completions](https://github.com/WTaoGitHub/cybercafe-maas/issues/139) | [多图、流式和结构化输出](../api/MULTIMODAL.md#chat-completions)，与 Responses 共享容量 |
| Qwen 对外模型 ID | [#141 内外 ID 一一映射](https://github.com/WTaoGitHub/cybercafe-maas/issues/141) | [Qwen4 与 Qwen3.5 的对外 ID](../api/README.md#qwen-模型-id)统一用于请求和响应，兼容内部 ID 输入。2026-12-18 [隔离及现役验收通过](../framework/MODEL-DETAIL.md#external-id-acceptance)，旧 Lite 已停用，仅保留历史占位 |
| E16 成功计量 | [#140 评审并收敛 MaaS 成功计量，复用 GPUStack 原生推理消耗统计](https://github.com/WTaoGitHub/cybercafe-maas/issues/140) | OPEN（[Next Release](https://github.com/WTaoGitHub/cybercafe-maas/milestone/1)，[按可选 X-Request-ID 查询同步计量状态与收据](../framework/USAGE-METERING.md#5-按请求号查询)已[发布到准生产并复测原有 13 个操作](../../results/e16-usage-82e674e1/LIVE.md)，[两款 OCR 真实出单、下载及旧版 Chat 透传验收通过](../../results/e16-usage-82e674e1/LIVE.md#真实-ocr-补充验收)，[保持已上线 API 兼容](../framework/USAGE-METERING.md#已上线-api-兼容边界)，暂缓异步关联、同步幂等和连续增量结算，[事件表方案](../framework/ENHANCEMENTS.md#e16-success-metering)待评审） |
| Qwen4 4080 SUPER UD-Q4_K_XL | [#130 单副本部署及推理调优](https://github.com/WTaoGitHub/cybercafe-maas/issues/130) | [A–D 上下文对照](../../results/qwen4-video-20261214/ADA-4080S-CONTEXT.md)中，v0.11.0-ada.4 双路 40K 回放 150 窗用时 15 分 29.21 秒，150/150 结构合格，正式批零回读。原 48K 短测 6 窗读回专家 309 MB。[48K 双路 ram 调优](../../results/qwen4-video-20261214/ADA-4080S-48K.md)中，D2 将显存预留降到 448 MiB，重载后 150/150 通过，15 分 33.30 秒，正式批零回读。[D2 近 48K 多图长稳](../../results/qwen4-video-20261214/ADA-4080S-D2-SOAK.md)双路 1 小时共 305 笔，每笔输入 46,004，最低剩余显存 827 MiB，正式批模型零回读，2 笔截断、2 笔顺序检查失败。未上线。[D2 46K 吞吐调优](../../results/qwen4-video-20261214/ADA-4080S-D2-46K.md)同机短测从 4.62 提至 4.96 窗/分钟。优胜组重载后双路 1 小时 317/317 通过，5.27 窗/分钟，专家零回读，最低显存余量 493 MiB，原部署已恢复。[P6 两项 P0](../../results/qwen4-video-20261214/ADA-4080S-P6-P0.md)在两台机器分别通过原始 150 窗和 46K 补测，常规吞吐 10.24、10.33 窗/分钟，专家读取均为 0 B，最低显存余量 835、511 MiB。[P6 已替换旧版](../../results/qwen4-video-20261214/ADA-4080S-P6-LIVE.md)，1/1，双路 49,152，46K 多图正式验收 6/6，专家回读 0 B。[v0.11.0-ada.1 双路复测](../../results/qwen4-video-20261214/ADA-4080S-V011-150.md)两组各通过 150 窗。按需查表平均少用 10.71 GiB，吞吐相差 0.9%，查表回读 981 MB。[原版双路 PLE 对照](../../results/qwen4-video-20261214/ADA-4080S-PLE-150.md)记录 v0.7.3-ada.2 基线。 |
| Q4EGO-INC-001 | [#172 现役 Q4 在多图标注中返回越界置信度](https://github.com/WTaoGitHub/cybercafe-maas/issues/172) | OPEN（[全量对照](../../results/qwen4-ud35-20261231/README.md#输出与裁判核验)现役 704 窗中 1 窗的 confidence 为 −1，模板 strict=false） |
| Qwen4 Dynamic v3.5 双路对照 | [#130 独立部署](https://github.com/WTaoGitHub/cybercafe-maas/issues/130#issuecomment-8250418651) | [4080 SUPER 回放](../../results/qwen4-ud35-20261231/PERFORMANCE.md)现役 10.34 窗/分钟，v3.5 为 9.04，专家回读 26.03 GB。候选第 53 窗起点重复，见 [Q4LAN-INC-001](https://github.com/WTaoGitHub/cybercafe-maas/issues/142#issuecomment-8250770417)。[EgoHome 137 片段](../../results/qwen4-ud35-20261231/README.md)现役 PSD 53.62、候选 52.03，差值区间包含零。独立路由 1/1，未切换线上服务。 |
| Qwen4 5070 UD-Q4_K_XL | [#130 单副本部署及推理调优](https://github.com/WTaoGitHub/cybercafe-maas/issues/130) | [5070 独立路由已切换到 U](../../results/qwen4-video-20261214/BLACKWELL-5070-U-LIVE.md)，预热一次后五个 60 图窗口平均 13.74 秒，模型回读 0 B，最低可用内存采样值 2.02 GiB。见 [U 与 N 的 150 窗对照](../../results/qwen4-video-20261214/BLACKWELL-5070-U-150.md)、[专家交换与分块](../../results/qwen4-video-20261214/BLACKWELL-5070-U-TUNING.md)、[N 与 M 的 150 窗对照](../../results/qwen4-video-20261214/BLACKWELL-5070-N-150.md)、[N–P 对照](../../results/qwen4-video-20261214/BLACKWELL-5070-PLE.md)、[H–M 对照](../../results/qwen4-video-20261214/BLACKWELL-5070-HM.md)及 [M 的 150 窗复验](../../results/qwen4-video-20261214/BLACKWELL-5070-M-150.md) |
| Qwen4 5070 NVFP4 | [#164 无盘单卡部署与 UD-Q4_K_XL 同参对照](https://github.com/WTaoGitHub/cybercafe-maas/issues/164) | [60 图回放](../../results/qwen4-video-20261214/NVFP4-5070.md)通过，保留独立鉴权路由。[150 窗单路对照](../../results/qwen4-video-20261214/NVFP4-5070-150.md)已完成。[单路调参](../../results/qwen4-video-20261214/NVFP4-5070-TUNING.md)吞吐提高 16.6%，请求期零回读，149/150 窗通过标注检查。[双路对照](../../results/qwen4-video-20261214/NVFP4-5070-DUAL.md)中 B 组吞吐比当时的单路高 16.0%，回读 3.58 GB。[双路调参](../../results/qwen4-video-20261214/NVFP4-5070-DUAL-TUNING.md)后 G 比 B 吞吐提高 3.9%，150/150 结构通过，正式批零回读。[正式 G 组复测](../../results/qwen4-video-20261214/NVFP4-5070-G-REPLAY.md)再次零回读、150/150 通过。结合 [D 组 150 窗](../../results/qwen4-video-20261214/NVFP4-5070-V012-D.md)和[同机 10 窗内容对照](../../results/qwen4-video-20261214/NVFP4-5070-GD-10.md)，此前选用 G 组双路。现已将 [G48-S3 单路](../../results/qwen4-video-20261214/NVFP4-5070-G48-S3.md)设为 [5070 默认配置](../../deploy/gpustack-models/models/qwen4-35b-a3b-nvfp4-5070.yaml)，上下文 49,152，[原位替换验收通过](../framework/MODEL-DETAIL.md#nvfp4-g48-s3)。[MaaS 接入 #166](https://github.com/WTaoGitHub/cybercafe-maas/issues/166) 已[上线验收](../framework/MODEL-DETAIL.md#nvfp4-5070)，对外 ID 为 `Qwen4-35B-A3B-Lite-EDL-NVFP4` |
| Qwen4 视频标注质量 | [#171 现役 9B 语义裁判与 EgoHome 量化对照](https://github.com/WTaoGitHub/cybercafe-maas/issues/171) | [137 片段实测](../../results/egohome-20261231/README.md)中 Q4 为 52.40、NVFP4 为 56.52，真实文本抽查与裁判一致 86/100。[分段归因](../../results/egohome-20261231/BOUNDARIES.md)已复测帧率、切窗、提示词及逐图编号。[两项 P0 全量对照](../../results/egohome-20261231/P0.md)中，逐图编号后分段 F1 为 17.67% 和 17.33%，叠加合并损失召回与语义覆盖。[复测工具](../../tests/deploy/qwen4_video/egohome_eval/README.md) |
| Qwen4 多图长稳 | [#142 Q4_K_XL 双路多图视频标注 12 小时压测](https://github.com/WTaoGitHub/cybercafe-maas/issues/142) | OPEN（[局域网首轮报告](../../results/qwen4-lan-20261216/README.md)，Q4LAN-INC-001 标注顺序校验曾中断首轮，[独立压测包](../../tests/deploy/qwen4_video/LAN-12H.md)支持公网网关与 MaaS 入口，可调并发与时长，按协议完成情况生成 HTML 报告） |
| MaaS 模型服务发布 | [#169 原位替换与独立新增](https://github.com/WTaoGitHub/cybercafe-maas/issues/169) | [发布操作](../../deploy/maas/MODEL-ONBOARDING.md#原位替换与独立新增)保留原 ID 与授权，[P6 48K 已上线](../../results/qwen4-video-20261214/ADA-4080S-P6-LIVE.md#maas-原位替换验收)，双路 60 图和收据核对通过。 |
| E14 模型详情与名称唯一性 | [#146 精简模型详情与 ID 校验](https://github.com/WTaoGitHub/cybercafe-maas/issues/146) | CLOSED（[测试环境部署与验收](../framework/MODEL-DETAIL.md#live-acceptance)，五款详情、兼容名、实际任务结果及独立密钥撤权通过） |
| 同步推理超时 | [#154 按模型设置同步总时限与流式首段、停顿时限](https://github.com/WTaoGitHub/cybercafe-maas/issues/154) | OPEN（[新 PC 现役部署与长输出验收通过](../../results/sync-timeouts-20261222/LIVE.md)，[隔离验证旧时限](../../results/sync-timeouts-20261222/REPORT.md)，[计时与重试规则](../api/README.md#生成模型同步超时)，[发布步骤](../../deploy/maas/MODEL-ONBOARDING.md#设置同步生成时限)） |
| E18 | [#156 MaaS 内部统一诊断日志与按请求、任务排障](https://github.com/WTaoGitHub/cybercafe-maas/issues/156) | CLOSED（[首版设计已冻结](../framework/MAAS-LOGGING.md)。[阶段 1 原版基线与工期复核](../../results/e18-phase1/README.md)已记录。公共模块和查询工具已通过[阶段 2 独立验证](../../results/e18-phase2/README.md)。[阶段 3 业务接入与回归](../../results/e18-phase3/README.md)已完成。[阶段 4 隔离验收与回退](../../results/e18-phase4/README.md)已执行，回退通过。[定向复测](../../results/e18-phase4/ATTRIBUTION.md)后完成[恢复期归因](../../results/e18-phase4/RECOVERY.md)。[关闭计时探针的三组对照](../../results/e18-phase4/OUTPUT-MODES.md)未复现整段 P95 持续退化，恢复早期提交与轮询仍有尾延迟风险。[正式对照](../../results/e18-phase4/RELEASE-CHECK.md)和[运维核对](../../results/e18-phase4/RELEASE-OPS.md)已执行。[八项定向复核](../../results/e18-phase4/RECHECK.md)已完成。四项 P95 通过，四项 P99 未再持续越界。[最终评估](../../results/e18-phase4/FINAL-ASSESSMENT.md)发现同批数据另有两项 P95 超线和一项 P99 持续越界，原口径暂缓发布。[修订口径评估](../../results/e18-phase4/CLOSEOUT.md)通过五项检查，停止同构压测。[准生产已上线](../../results/e18-phase4/LIVE.md)，首次启动失败后回退并重建配套快照，二次切换通过。[真实异步任务](../../results/e18-phase4/LIVE.md#真实异步任务验证)已用 OvisOCR3 验证通过，[三角色 24 小时留存](../../results/e18-phase4/LIVE.md#满一天留存验收)通过） |
| E19 | [#161 在同步推理结算日志中记录准入、首段正文和上游调用耗时](https://github.com/WTaoGitHub/cybercafe-maas/issues/161) | OPEN（[详细设计和实施计划](../framework/E19-SYNC-INFERENCE-TIMING.md)已冻结，未实现、未部署） |

## 状态和职责

- GW-20261028-001仍未关闭：已修复控制端可复现的返回包误拦截，三轮回归通过；原始503缺源端口证据，保持观察，generation48已接单。详见[后续报告](../../results/maas-gateway-503-followup-20261029/REPORT.md)，不上传原始私有规则。
- E3两GPU基础试点已验收：[报告](../../results/maas-e3-completion-20261029/REPORT.md)。随后追加[E3-TUNE设计](../framework/E3-TUNING-PLAN.md)，#4重新跟踪待实施范围：4/6/8及条件更高副本/执行器/并发，队列和claim，模型专属profile及整组复核。本轮仅计划，不把基础试点等同性能最优，也不启动负载。
- E5正常首启/冷拉取/双克隆与当前拓扑隔离已通过，异常矩阵及E5.F1–F5、新快照网络继承另列。E5.NET是跟踪编号，不新增或重排增强范围。
- E6已完成，创建后按completed关闭归档，不能当作待开发任务。
- AUTH为服务级认证解耦的跟踪编号，低优先级暂缓；实际下游联调不属于本系统执行队列。
- priority标签仅表达已存在的决策，未明确分级的任务不擅自指定等级。status:planned表示已登记，具体部分完成/待验收等状态以正文为准；暂缓/候选使用status:deferred。
- 本文件为登记快照，后续实施应同步更新Issue和项目计划；GitHub状态不会自动反写文档。

依据：[增强计划](../framework/ENHANCEMENTS.md)、[本地问题索引](README.md)、[当前执行顺序](../framework/NEXT-STEPS-20261027.md)。

2026-10-29 E3新复测因测试采样工具对零副本可选指标处理错误而中断，未出现新503、未完成新容量点。修正已发布，服务恢复且未自动重开，见[记录](../../results/maas-e3-final-20261029/REPORT.md)。

2026-10-29新增[PP-OCRv4部署参数优化专项](../framework/ENHANCEMENTS.md#pp-ocrv4-tuning)，在E10/#11跟踪参数配置化、线程、缩放、质量和能效验证，与E3/#4的副本/并发验收互相引用。当前仅登记，先取得E3固定参数基线，不改变主线顺序，不启动线上调参。

2026-10-30 E3-TUNE：T0–T3（含12档）完成，T4队列45点完成但无合格队列，HTTP/T5/T6未运行；已按中断规则恢复原4/4/4/4、2+2、generation164并通过真实探针。#4继续开放，文件生命周期性能风险在#21单独跟踪，不能视为所有拒绝的已证实根因。详见[本轮报告](../../results/maas-e3-tune-20261029/REPORT.md)。

2026-10-30 #21有界扫描/单协调者/锁竞争修复已上线，新profile三轮60秒基线及1,629任务对账通过。#21保留跟踪后续容量影响，#4仍待新profile候选/队列及后续验收，旧失败不改判。见[修复报告](../../results/maas-artifact-gc-20261030/REPORT.md)。

2026-10-30 用户决定将上传/结果保存共享文件写入锁竞争仅作观察，暂不安排增强，未证实当前瓶颈；记录为[OBS-20261030-001](OBS-20261030-001.md)，复用#21备注，不新增Issue或开发排期，不启动周期监控。
