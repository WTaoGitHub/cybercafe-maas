# Unlimited-OCR-2 MaaS 收据隔离验收

2026-12-07，北京时间。MaaS 候选接入上一轮 SGLang 的任务级用量。上一轮 18 笔真实推理已在 GPUStack v2.2.3 上验证字段透传。本轮在本机独立 PostgreSQL 16.16 数据库使用实际 MaaS 任务 API、执行器、结果文件和收据查询。逻辑网关响应由 HTTP 测试替身提供，便于构造缺失和无效字段。现网 MaaS 收据及运行配置保持现役版本。 [上游实测](../20261207-document-token-candidate/REPORT.md) · [Issue #11](https://github.com/WTaoGitHub/cybercafe-maas/issues/11)

## 接入口径

文档首先通过既有结果完整性检查。MaaS 从同一响应的 `usage.document_tokens` 读取输入、输出两个计数。两项须为 0 至 `2^63-1` 的整数。有效时写入 `available` 和 `source=upstream_reported`。缺少用量或统一字段时写入 `UPSTREAM_USAGE_ABSENT`，对象或成员无效时写入 `UPSTREAM_USAGE_INVALID`。两种不可用情况的输入、输出均为 `null`，仍保留 OCR 结果和成功页数。

计量路径无需窗口 token 诊断。MaaS 保留窗口完成标记和页覆盖的结果校验，用来判断整份 OCR 是否成功。每份完整结果和收据继续在同一成功事务内提交。旧收据保持原值，现有 JSONB 存储无需迁移或回填。 [文档适配器](../../../maas_platform/document_ocr.py) · [计量实现](../../../maas_platform/metering.py)

## 验收矩阵

| 逻辑网关样本 | OCR 结果 | 成功页 | Token 收据 |
| --- | --- | ---: | --- |
| 单页，统一输入及输出均为 0，省略拆窗元数据 | 成功 | 1 | `available`，0 / 0 |
| 两窗，只提供统一 token 对，省略逐窗 token 数 | 成功 | 4 | `available`，3621 / 185 |
| 两窗，旧总量与逐窗 token 数均和统一用量冲突 | 成功 | 4 | `available`，510 / 21 |
| 完全缺失用量对象 | 成功 | 1 | `unavailable / UPSTREAM_USAGE_ABSENT` |
| 仅有旧标准项、旧实验字段和逐窗计数 | 成功 | 4 | `unavailable / UPSTREAM_USAGE_ABSENT` |
| 统一字段为 `null` | 成功 | 4 | `unavailable / UPSTREAM_USAGE_INVALID` |
| 统一对象缺少输出 | 成功 | 1 | `unavailable / UPSTREAM_USAGE_INVALID` |
| 响应截断，仍携带有效统一计数 | 失败 | — | 无成功收据 |

对成功样本核对结果文件、按任务查询和按收据 ID 查询的一致性。三处显式 `usage_type=tokens` 查询在可用时只返回成对计数，不可用时返回 HTTP 422 `USAGE_TYPE_UNSUPPORTED`。既有历史原因 `DOCUMENT_WINDOW_USAGE_UNVERIFIED` 仍可读取。单元检查覆盖错误类型、负数、浮点、布尔值和越界。 [文档集成测试](../../../tests/maas/test_document_tasks_integration.py) · [计量单元测试](../../../tests/maas/test_metering.py)

## 回归结果

- 计量、文档适配器和预处理单元测试 60 项通过。
- 独立 PostgreSQL 的文档任务、一般计量和文档上传集成测试 59 项通过。测试复用了项目已有的数据库、任务 API 和逻辑网关替身。
- 基于上轮证据重放 18 行，候选及旧模式的上游验收器均通过，错误的逐窗诊断仍由验收器拒绝。OpenAPI 通过结构、12 个端点及 44 个例子的校验。
- MaaS 全套初跑 1,222 通过、7 跳过、29 失败和 1 项测试环境启动错误。对涉及失败的 7 个文件分别跑基线 `ce5cd29` 与候选，两边同为 45 通过及同一组 29 失败。唯一启动错误来自计量授权夹具的 Unix socket 路径过长，换用短路径后该用例通过。

本轮使用网关替身验证收据，GPUStack 与 SGLang 的实际推理证据来自上一阶段。现役能力接口继续公布页计量。
