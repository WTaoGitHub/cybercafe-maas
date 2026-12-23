# E18 隔离验收复跑

[结论与边界](README.md) · [分轮数据](METRICS.md) · [冻结门槛](../../docs/framework/MAAS-LOGGING.md#8-验收与回退)

## 隔离条件

- 每次新建私有工作目录和独占资源前缀，登记 PID、容器、镜像、套接字、端口和测试标识。只用本次创建的数据库、结果目录和测试密钥。结束后检查所有子进程已退出，先保存脱敏聚合再清理。禁止把客户库、现役结果卷或配置目录挂为可写。
- 原版取 `8fea9567`，候选业务源码取 `8e13c179`。在同一依赖基座上以原版完整 `maas_platform/` 构建原版，用它作为 [Dockerfile](../../deploy/maas/control-plane/config/maas-core/Dockerfile) 的 `MAAS_BASE_IMAGE` 构建对照候选。另按[默认构建说明](../../deploy/maas/control-plane/README.md#核验业务镜像)复核。每个版本将对应 Git 归档内 `maas_platform/` 的文件清单、SHA-256 与镜像内实际文件逐个对照。不得混入宿主源码。
- 下列容器默认用 `--network none`。API 和模拟上游只在容器内回环监听 49721、49722。使用单独的 PostgreSQL 16，各实例仅在私有 Unix 套接字目录监听 49723。挂载为 `/pg-socket:ro`，用户 `e18`。仅在断网、套接字不共享给其他应用的临时实例中使用本地信任认证。数据库数据随测试实例销毁。回归夹具会删除测试库 schema，须与对照、回退库分开。
- 业务镜像以原用户运行。挂载测试目录 `tests/maas` 为 `/tools:ro`、同源 `maas_bench` 为 `/app/maas_bench:ro`、查询脚本为 `/app/scripts/maas/log_trace.py:ro`。挂载空目录 `/runs` 并给 UID 10001 写权限。容器环境设 `PYTHONPATH=/app:/tools`、`PYTHONDONTWRITEBYTECODE=1`。不要传入宿主的业务环境变量。

## 固定负载

[同一个生成器](../../tests/maas/benchmark_e18_baseline.py)在两个版本上使用同一套 Mock、输入和到达时钟。每轮创建空库 `e18_test`，结束后销毁该库。先对原版校准，收到 429、漏发或无法排空的稳态不得用作稳定点。以下示例的速率只适用于本次主机和资源约束。

```bash
# 每条命令在对应独立容器中执行，目录名每轮更换。
python -B /tools/benchmark_e18_baseline.py /runs/cal --isolated-socket --rate 10 --seconds 40 --burst 20
python -B /tools/benchmark_e18_baseline.py /runs/a1 --isolated-socket --rate 8 --seconds 252 --burst 20
python -B /tools/benchmark_e18_baseline.py /runs/b1 --isolated-socket --rate 8 --seconds 252 --burst 20 --candidate
```

重复到 A3、B3。每轮用 3 核 CPU 配额、8 GiB 内存上限，测试数据库用 3.5 核配额、1 GiB 上限。容器文件描述符上限 1,024，测试子进程软上限 96，使文件描述符允许的本地名额最多为 8，同时核对内存约束。测试使用真实业务工厂和三进程，仅对配置加载注入隔离设置。真实命令与配套模型快照另行验证。每次保存 `summary.json` 并核对进程退出码、成功数、收据、额度新鲜度、就绪积压、边界误差及丢失。

MyMacbook 参照[阶段 1](../e18-phase1/README.md#复现方法)，用同一个测试文件，分别将原版或候选版源码归档目录设为 `PYTHONPATH`，候选加 `--candidate`。正式参数为 `--rate 9.6 --seconds 210 --burst 26`。轮询补测仅把稳态缩为 10 秒，增加按轮询开始时间分段的输出。首次正式对照只统计了整轮轮询。

## 进程、短流和回退

另建空库 `e18_gate_test`，在独立容器间沿用该库及同一 `/runs`。每个步骤都等上一步退出，禁止双发布者。每步按当前镜像生成合成模型名称和能力快照。使用[模拟上游](../../tests/maas/e18_isolated.py)、[进程驱动](../../tests/maas/e18_gate.py)、[阻塞及计时探针](../../tests/maas/e18_process_probe.py)和[启动失败测试](../../tests/maas/e18_failures.py)。

| 镜像 | 命令 | 观察 |
|---|---|---|
| 任一 | `python /tools/e18_isolated.py setup` | 仅第一次运行，生成合成凭据和受控模型配置 |
| 原版 | `python /tools/e18_gate.py original` | 创建初始任务，探针恢复，暂停排空 |
| 候选 | `python /tools/e18_gate.py candidate` | 启用部署工厂，检查新旧结果 |
| 原版 | `python /tools/e18_gate.py rollback` | 恢复旧命令、工厂、配套快照和原日志方式 |
| 候选 | `python /tools/e18_failures.py` | 用新旧日志核对查询，分别在可写和已堵塞的管道验证异常路径 |
| 原版 | `python /tools/e18_gate.py reference` | 长任务与真实续租对照 |
| 候选 | `python /tools/e18_gate.py normal`、`blocked`、`recover` | 三个独立步骤。观察正常退出、堵塞退出、恢复后排空。每个分支至少一分钟 |

短流正式补测在新目录、新库中完成。三轮交替运行原版和候选，每步加 `--samples 40`，第二轮起原版用 `rollback`。每次退出立即另存该步聚合，避免同名文件被下一轮覆盖。单独复核时用 `--focus --samples 160`，每版每轮各 160 笔单片 Chat、单片 Responses 及 40 笔 128 片 Responses 慢读。每组结束回退到原版。注入探针只用于测试进程，部署工厂、正常切换和回退直接用原始命令，监听地址和端口限制在测试环境。

## 回归与真实抽验

- 在独立 `e18_order_test` 设置 `MAAS_TEST_DATABASE_URL`，提供 pytest、OpenAI SDK、Nginx，禁用额外 pytest 插件和缓存。用 `python -m pytest -q -s` 分别单跑 `test_single_slot_sync_priority_integration.py`、在同一进程先跑 `test_metering_integration.py` 再跑前者。按仓库结构提供测试、部署模板、脚本及同版本包，查询工具需从仓库相对路径校验内部帧。分别在两版显式运行 [e18_claim.py](../../tests/maas/e18_claim.py)，不要并发使用同一测试库。
- [真实链路](../../tests/maas/e18_real.py)只运行一次，须有授权的 GPUStack 逻辑入口和可用测试身份。用全新的 `e18_real_test` 和独占的空 `/runs`。仅本步需要访问宿主回环的 `MAAS_GPUSTACK_URL`，先确认测试端口空闲。将模型目录、策略、能力快照、推理测试密钥及只读额度观察密钥分别只读挂到 `/source/{catalog,policy,capabilities,infer,observe}`。核实模型授权、文本模型就绪、OCR 已停，再在候选容器执行 `python /tools/e18_real.py`。模型状态与前提不符时重新评估抽验条件，禁止脚本自行调节副本。结束核实测试任务已取消、无占用、无未知状态，仅归档聚合。故障注入和压测不使用该入口。

在候选镜像内的测试仓库根目录执行以下 Bash 命令复跑 17 个文件。仅可连接上述独立回归库。

```bash
python -m pytest -p no:cacheprovider -s -q tests/maas/test_{diagnostics,diagnostics_entry,diagnostics_dispatch,diagnostics_sync,diagnostics_task,log_trace,executor_drain,chat_integration,chat_stream_integration,responses_integration,sync_timeouts,capacity,automatic_capacity_integration,capacity_admission_integration,metering,metering_integration,single_slot_sync_priority_integration}.py
```
