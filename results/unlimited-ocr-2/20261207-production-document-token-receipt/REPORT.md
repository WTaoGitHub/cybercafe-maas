# Unlimited-OCR-2 正式收据切换

2026-12-07，北京时间。文档任务同库切换至正式文档 token 收据。正式 GPUStack 逻辑模型和路由使用原 ID，识别结果与收据继续保存在原库和原制品卷。文档任务详情的默认用量继续返回成功页数，可用收据支持显式查询 `usage_type=tokens`。 [Issue #11](https://github.com/WTaoGitHub/cybercafe-maas/issues/11)

## 制品与切换

- SGLang 正式模型摘要为 `sha256:d83e1b9fd9edd1277e708b6729f236d324771056b60797633391068de9c0dbe4`。通过仓库按不可变摘要读取回核及镜像内自检。使用独立 GPUStack 自定义后端的原生就绪检查。
- MaaS 发布源码为 `293f79c568814a445f6f75ecba86b40cb9c32b23`，正式镜像 ID 为 `sha256:e68b189969c36278fecbb1069b931e1fe01d47b3baf9e73c79358f0b8b1a926c`。API、执行器和容量观察器使用同一镜像。模型目录修订为 `unlimited-ocr-2-0480966-document-v2-nfs-native-r1-tokens-r1`。摘要准入及文档、计量相关回归 61 项通过。
- 冻结文档并排空在途活动。直接路由通过原生访问策略短暂关闭，真实凭据验证无法继续提交。随后通过原生 GPUStack 更新更换后端并重建副本，恢复原路由和授权。两个新实例均读到实际监听和 SGLang 就绪日志。集合校验仅排除原生就绪后派生的 `max_model_len`。
- 正式 MaaS 镜像使用隔离库接入已切换的 GPUStack 目标。单页、四页、十页分别核验 909／42、3621／185、9045／459。截断为 `OUTPUT_INVALID`，无收据。既有 MaaS 镜像在回退演练中可读取新版持久化的 `available` 收据。
- 共享派发短时暂停并完成现行活动排空，随后成套切换 MaaS 三角色。新鲜容量预算为 7，PP-OCR、Unlimited-OCR-2、OvisOCR3 的真实恢复探针均通过。之后解冻文档。副本调节器恢复 Apply，最终 2/2、无未决写入。

## 客户入口验收

| 样本 | 任务 | 输入 token | 输出 token | 收据 |
| --- | --- | ---: | ---: | --- |
| 单页 150 DPI | 成功 | 909 | 42 | `available / upstream_reported` |
| 四页 200 DPI | 成功 | 3621 | 185 | `available / upstream_reported` |

两笔均核对任务状态、默认成功页数、同一收据在按任务和收据编号查询与结果文件中的值，以及账本仅一笔成功事件和一次确认派发。原幂等键重提返回原任务。现存旧版页收据仍返回原有 `unavailable`。

## 计费职责

MaaS 只出具用量收据。`tokens.status=available` 表示收据中的输入和输出 token 计数可用。是否扣费、按什么单位和费率计价，均由下游决定。下游实际扣费情况以其计费配置和账单流水为准。本次上线验收的范围是 MaaS 收据。

## 回退与清理

正式发布记录已更新。原 GPUStack 模型配置及原 MaaS 镜像、目录、部署配置保留，发布材料摘要校验通过。按受控手册冻结和排空后回退，既有收据按原记录读取。 [回退步骤](../../../deploy/maas/UNLIMITED-OCR-2-CONTROLLED-RELEASE.md#回退)

测试 MaaS 的两笔生产冒烟记录及四份制品已按精确 ID 清除。隔离 PostgreSQL 容器及卷、回环监听、临时文件及构建用镜像引用均已清理。GPUStack 复用了已授权的发布探针凭据，共用该凭据的 GPUStack 监测用量记录保留。正式镜像和回退制品作为发布资产留存。
