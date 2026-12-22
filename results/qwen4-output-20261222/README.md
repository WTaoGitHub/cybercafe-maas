# Qwen4 由引擎校验输出长度的隔离验收

2026-12-22 · [#151](https://github.com/WTaoGitHub/cybercafe-maas/issues/151) · [后续现役发布与客户入口验收](LIVE.md) · [调用规则](../../docs/api/MULTIMODAL.md#单次请求的输出预算) · [#154 超时设计](../../docs/framework/SYNC-INFERENCE-TIMEOUT.md)

**Chat 和 Responses 的流式、非流式请求都实际生成了超过 8,192 个 token。** 新 PC 上的隔离 MaaS 使用两个静态名额、独立项目和数据库，经现役 GPUStack 2.2.3 逻辑入口调用 `Qwen4-35B-A3B-Lite-EDL`。基于 [#154 现役版本](../sync-timeouts-20261222/LIVE.md)加载本次四个运行时文件，核对文件摘要并用现役目录副本预检、重新发布快照。五款公开模型的能力数据中，仅目标模型移除了 `limits.max_output_tokens`。详情保留默认 512、上下文 33,792、总时限 300 秒和流式首段、停顿各 120 秒。

本地使用独立 PostgreSQL、OpenAI Python SDK 2.54.0 和项目锁定的 PDF 依赖，覆盖同步请求、超时、计量、模型目录和发布、OpenAPI 及部署配置等 456 项，全部通过。OpenAPI JSON 与 YAML 一致，13 个操作和 178 个示例校验通过。

## 两轮双并发

每轮同时提交两笔请求，输入均为 86 个 token。用[复测脚本](../../tests/maas/fixtures/README.md#qwen4-同步长输出)的虚构城镇提示词，从发出请求计时至收到终态。时间单位为秒，未注入等待。输出长度随采样变化。

| 轮次 | 接口 | 流式 | 申请 | 实际输出 | 总耗时 | 首段 / 最大正文间隔 | 结束原因 |
|---|---|---|---:|---:|---:|---|---|
| 1 | Chat | 是 | 16,384 | 16,384 | 125.836 | 0.534 / 0.036 | `length` |
| 1 | Responses | 否 | 10,240 | 9,617 | 85.138 | — | `completed` |
| 2 | Chat | 否 | 9,216 | 9,216 | 80.733 | — | `length` |
| 2 | Responses | 是 | 9,216 | 9,216 | 79.662 | 0.517 / 0.027 | `incomplete`，原因 `max_output_tokens` |

第一轮 Chat 持续超过 120 秒，正常收到结束标记。达到申请上限时正文可能截断。没有实机等待 300 秒触发超时，超时分支由[本地回归](../../tests/maas/test_sync_timeouts.py)覆盖。

## 申请值和上下文边界

- **申请 30,960**。Chat 与 Responses 各一笔短文本输入，均为 30 个输入 token、2 个输出 token。用四张 128 × 128 纯色 JPEG 要求选出蓝图，分别以对外 ID 和内部 ID 调用流式 Chat 的 `max_tokens`，每次输入 312、输出 2，均返回正确字母和 `[DONE]`。合成样例没有使用原客户图片。
- **差一个 token**。同一短文本输入占 30 个位置，两种接口各发两笔。申请 33,754 时通过，申请 33,755 时均返回 400。与 [Basalt-Ada 预留 8 个位置的校验](https://github.com/KurrynDev13/Basalt-Ada/blob/c09481d520ff8a202912ac9254a352616bae1213/src/program/serve/request_image.cpp#L34-L49)一致。
- **超出上下文**。四种组合各申请 33,792，均在正文前返回 `400 UPSTREAM_REJECTED`，提示缩短输入或降低输出上限，未回显上游配置。
- **计量**。16 笔活动均已结清，10 笔成功各一条用量事件和一张收据，逐笔比对列表和详情。6 笔明确拒绝均未计量，无 `UNKNOWN`。执行期限与活动创建时间相差 300.006–300.024 秒。

隔离入口已移除，测试数据库、临时容器和文件已清理。本轮未切换现役 MaaS，未经过客户 Nginx、动态准入或下游网关。发布时需按[模型发布流程](../../deploy/maas/MODEL-ONBOARDING.md#publish-models)一并切换代码和重建后的能力快照，保留模型 ID 和部署。
