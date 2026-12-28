# MaaS 结构化输出诊断上线与 15 条样本复测

2026-12-28 北京时间 · MyMacbook、新 PC 准生产 · [#144 公网结构化输出](https://github.com/WTaoGitHub/cybercafe-maas/issues/144) · [#156 诊断日志](https://github.com/WTaoGitHub/cybercafe-maas/issues/156)

**60 次业务调用未复现围栏。另两条主动要求围栏的阳性对照均命中，62 次日志判断与客户端原文一致。** 这验证了本轮检测和比对方法，第三方历史异常尚无同一请求的证据。

## 业务复测

11:00:58–11:05:27。使用与[原始 Chat](CHAT-20261228.md) 和 [Responses](EVALSCOPE-20261228.md) 相同的 15 行、738 张图片及 `Qwen4-35B-A3B-Lite-EDL`。Chat 只插入模型字段，Responses 按[离线工具](../../tests/deploy/qwen4_video/evalscope_responses.py)转换。两种协议均保留原提示词、Schema、`strict=false`、流式、关闭思考及 8,192 输出上限。每行分别发公网和私网各两种协议。每次最多两路，同时发往两个入口的协议不同，下一组互换，无自动重发。30 对同协议请求体摘要和输入用量均相同。

| 客户端入口 | MaaS 看到的协议 | 入站、出站均有 Schema 且定义相同 | 正文含围栏 | 原文通过 Schema | 输入 / 输出 token 合计 |
|---|---|---:|---:|---:|---:|
| 公网 Chat | Chat | 15/15 | 0/15 | 15/15 | 308,262 / 13,633 |
| 公网 Responses | Chat | 15/15 | 0/15 | 15/15 | 308,262 / 12,549 |
| 私网 Chat | Chat | 15/15 | 0/15 | 15/15 | 308,262 / 10,774 |
| 私网 Responses | Responses | 15/15 | 0/15 | 15/15 | 308,262 / 12,962 |

客户端均收到 HTTP 200 及正常终态。按协议顺序拼接正文，不去围栏直接校验。两组 Responses 均逐字对照增量与完成事件正文。MaaS 观测到 45 次 Chat 正常结束，15 次 Responses 正常完成。60 次均为 `in_format=out_format=json_schema`、`in_strict=out_strict=false`、`schema_equal=true`、`fence=false`。MaaS 收到的 15 次 Responses 另有 `final_fence=false`。

**公网转换的证据边界**。32 次私网请求按调用方请求号关联执行记录，并核对响应头中的 MaaS 服务端请求号。30 次公网执行没有请求号关联记录，按客户端时间窗（两端各放宽 250 毫秒）、同一模型、输入与输出 token 数匹配，排除已关联的私网调用，每笔只有一个候选且不重复。由执行摘要关联到对应结算日志。时间窗内该模型没有其他成功收据，未见日志丢失事件。公网 Responses 匹配到的 15 条 MaaS 日志均为 Chat，支持协议在到达 MaaS 前已转换的判断。仅凭 MaaS 无法确定转换组件，也无法比较公网客户端原始定义与 MaaS 入站定义。公网扣费未核验。

## 检出与归因验证

- **阳性对照**。复测前，私网两个接口各发一条无格式约束的短请求，明确要求返回带 Markdown 围栏的 JSON。两次原文均含围栏，直接解析失败，去掉围栏后均可解析。日志均为 `in_format=out_format=missing`、`in_schema=out_schema=false`、`fence=true`。Responses 的 `final_fence=true`。这两次有意请求围栏，未计入业务复现率。
- **现场查询**。用[请求追踪工具](../../scripts/maas/log_trace.py)分别抽查两条阳性对照和两条私网首行样本，均查到准入与结算摘要。全部 62 次各有一条正常结算、一份用量匹配的最终收据。对照[字段与归因说明](../../docs/framework/MAAS-LOGGING.md#format-trace)，下次第三方出现异常时，优先收集时间、模型、实际接口、响应请求号、输入与输出用量和脱敏后的格式字段。缺少唯一匹配时保留未知。
- **隔离验证**。MyMacbook 使用独立 PostgreSQL 和模拟 GPUStack，319 项回归通过，含 [25 项格式诊断测试](../../tests/maas/test_format_trace.py)。覆盖流式和非流式、入站缺失、适配时丢弃或改写定义、约束保留但上游正文带围栏、跨片检测、断流、脱敏及诊断异常隔离。未在准生产注入参数丢失或改写故障。

## 发布与清理

- [实现 5207f37d](https://github.com/WTaoGitHub/cybercafe-maas/commit/5207f37dda35e3af2befec7dd594f154e911c790) 在新 PC 的 [NVFP4 发布版本](../../docs/framework/MODEL-DETAIL.md#nvfp4-5070) 上更新 6 个 MaaS 文件，发布前后核对摘要。候选快照 `282dc3e5aa60`，原快照 `bc41c2654dbd`。复核目录、模型能力、部署记录、绑定与容量策略均未变化。API、执行器、容量观察器、日报四个服务使用同一新镜像。未修改 GPUStack、KC 或 KeyCompute。
- 10:59:42 暂停接单，确认排空。10:59:52 三个在线模型恢复探针通过，恢复接单。复测后 API 健康，同步额度 26，在途、等待和积压均为 0，历史 `UNKNOWN` 维持 298。现役清单的 `format_diagnostics_release` 指向发布记录和配套回退命令。旧清单副本仅作备查，按切换前核实的运行配置回退。本次未执行现役回退。
- 按专属请求号、服务端请求号、执行摘要、时间及用量核对后，清除 32 笔私网验收关联、收据、用量事件和活动记录，逐表复查为 0。公网调用保留真实计量，保留正式维护和恢复审计。未归档客户正文、提示词、图片、凭据或私有日志。
