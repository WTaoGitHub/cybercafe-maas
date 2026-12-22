# E18 阶段 3 · 业务接入与回归

2026-12-22 · [#156](https://github.com/WTaoGitHub/cybercafe-maas/issues/156) · [冻结设计与实施计划](../../docs/framework/MAAS-LOGGING.md#7-实施计划) · [受测代码](https://github.com/WTaoGitHub/cybercafe-maas/tree/0808ce23de3223cf115a28828f84090916b273c5)

**阶段 3 代码接入完成。** MyMacbook 上最终联合回归 630 项通过，另有 1 项公共模块进程测试通过。未部署，未启动阶段 4。这里的耗时只描述隔离用例，不能据此判断推理延迟、吞吐或发布条件已达标。

## 接入与证据

| 边界 | 已核对行为 |
|---|---|
| [部署入口](../../maas_platform/api_entry.py)和[启停测试](../../tests/maas/test_diagnostics_entry.py) | 仅修改 maas-core 的 API 命令，保留 Uvicorn 工厂模式。关闭访问日志，保持 `uvicorn.access.hasHandlers()` 为假。业务导入和配置失败非零退出，受保护日志器不回显原文。嵌入应用不启动写线程、不改宿主处理器。迁移与清理失败后仍停写，三个入口保留晚到消息保护。 |
| [请求关联](../../maas_platform/api.py)和[同步回归](../../tests/maas/test_diagnostics_sync.py) | 提交返回后、响应组装前记录服务端请求号和任务号。覆盖普通任务、快捷 OCR、URL 预检复用、冲突及提交确认丢失。快捷 OCR 的备用幂等键顺序不变，日志不含客户请求号。并发请求的执行摘要与准入决定逐一对应。 |
| [准入与派发](../../tests/maas/test_diagnostics_dispatch.py) | 同步授权、429、503、提交异常均在事务退出后投递一次。提交异常未向上游发送。空领取与领取异常在休眠或返回前投递，取消不读取线程仍可能修改的暂存区。按原顺序排空或登记续租。 |
| [容量发布](../../tests/maas/test_capacity.py)与[降额回归](../../tests/maas/test_automatic_capacity_integration.py) | 同一连接中观察到版本 1、2、2、3，只投递 1、2、3。保留额度、决定时间及发送摘要断言。四组旧容量断言改读入队快照，未双写。 |
| [Chat](../../tests/maas/test_chat_stream_integration.py)、[Responses](../../tests/maas/test_responses_integration.py)与[超时](../../tests/maas/test_sync_timeouts.py) | 非流式、有无本地名额、1 或 100 个正文片段均只在原清理后投递。终帧前不插入日志调用。覆盖截断、缺终帧、断流和超时。模拟提交成功但确认丢失，保留 `unconfirmed/unknown` 与补结算的 `no_change/not_written` 两条事实，数据库仍只有一笔收据。 |
| [异步写回](../../tests/maas/test_diagnostics_task.py)与[文档任务](../../tests/maas/test_document_tasks_integration.py) | 事务和制品文件锁均释放后才投递。字段提取失败、队列异常、提交确认丢失未触发重做。覆盖结果保存失败后另行错误结算、取消、租约丢失及未知尝试重试。取消请求只记实际状态变化，`CANCEL_REQUESTED` 不代表执行已停止。批量恢复没有新增逐行日志，缺失的尝试仍查原账本。 |

对照阶段 2 末尾的 `a0cd68e1`，对改动的 16 个 Python 模块做静态检查。105 处 `execute` / `executemany` 的首参数表达式按文件去除空白差异后，内容及出现次数一致。没有新增数据库查询、网络调用、HTTP 中间件或逐片日志。增量 Dockerfile 静态包含上述模块，尚未构建或验证镜像内容。

## 有界领取和阻塞检查

[每次领取](../../maas_platform/capacity_trace.py)最多暂存 32 条拒绝，另保留一次实际领取决定。超出的拒绝计入丢失，继续筛选。示例绑定只有 1 个项目与模型组合，[阶段 1](../e18-phase1/README.md)隔离负载有 4 个组合。本次用 34 条合成拒绝加一次成功领取核对边界，确认 2 条超限被计数。未核对现役全部项目与模型组合数，切换前仍需核实这个上限。

[调度测试](../../tests/maas/test_diagnostics_dispatch.py)使用真实投递逻辑和模拟领取、续租，测试间隔缩短至 20 毫秒。下表是最终一轮的单次观测。时间从调用方在线程中即将返回任务时起算，续租则从登记 `active` 时起算。两种情况下都先登记后投递，未修改业务租期或运行时限。

| 队列 | 到登记 active | 登记到开始准备任务 | 前三次续租 |
|---|---:|---:|---|
| 有空位 | 0.039 ms | 0.236 ms | 20.664、40.908、61.671 ms |
| 已满 | 0.061 ms | 0.328 ms | 20.809、41.078、61.831 ms |

单独复跑[公共模块的进程测试](../../tests/maas/test_diagnostics_process.py)。停止读取 stderr 60.17 秒期间前台仍有 4,889 次采样。正常退出用时 0.010 秒，持续阻塞退出用时 0.768 秒，额外等待 0.758 秒，低于 1 秒门槛，无需强制终止。恢复读取分支报告丢失 5,048 条并继续写出。这项测试只覆盖独立 Python 进程。

## 复跑条件

MyMacbook，macOS Apple Silicon，Python 3.12.16、pytest 8.3.5、Uvicorn 0.34.2、OpenAI SDK 2.54.0、pypdfium2 5.15.2、PostgreSQL 16.16。使用项目测试依赖，设置 `MAAS_TEST_DATABASE_URL` 指向专用、可丢弃且库名以 `_test` 结尾的数据库。[测试夹具](../../tests/maas/test_integration.py#L16)会删除 e17 和 public 模式，禁止使用共享库或业务库。

在仓库根目录用 Bash 或 Zsh 运行以下两组测试。

```bash
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest -p no:cacheprovider -q -s \
  tests/maas/test_{chat_integration,chat_stream_integration,responses_integration,sync_timeouts,consumer_ocr,consumer_ocr_integration,inline_tasks_integration,openapi_examples,diagnostics_dispatch,diagnostics_entry,url_tasks_integration,log_trace,diagnostics,executor_drain,integration,document_tasks_integration,deadline_recovery_integration,ovis_ocr_integration,automatic_capacity_integration,diagnostics_task,model_name_records,capacity,capacity_admission_integration,single_slot_sync_priority_integration,diagnostics_sync,metering,dispatch_limits,gpustack_ready_dispatch}.py
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest -p no:cacheprovider -q -s tests/maas/test_diagnostics_process.py
```

第一组用时 99.54 秒，无跳过。5 条弃用警告来自 AnyIO 别名和已有多线程进程中的 fork。第二组用时 61.17 秒。第一组中的[数据库中断用例](../../tests/maas/test_integration.py#L483)需要外部协调停库与重启。此次用独立 Unix 套接字实例和 pg_ctl 配合 `MAAS_DB_FAULT_MARKER`，遵循[现有脚本](../../scripts/maas/test_db_interruption.py)的握手顺序。未配置该协调过程时应取消设置此变量，该用例将跳过。

## 发布边界

未切换现役日志消费者。候选镜像核验、高负载加短突发对照、业务进程阻塞及退出、真实 GPUStack 链路抽验和回退演练留在[阶段 4](../../docs/framework/MAAS-LOGGING.md#8-验收与回退)。沿用冻结的验收标准。
