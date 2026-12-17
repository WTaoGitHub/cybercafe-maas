# MaaS 按模型控制异步任务受理

[统一任务库](MODEL-ONBOARDING.md#长期架构决策)中的所有异步模型共用这套控制。冻结只阻止指定模型在所有项目中的新异步任务。已有任务继续执行，查询、取消、下载和其他模型的受理不受这项冻结影响。需要同时停止同步流量时，另行控制该模型的同步入口。

## 冻结、检查排空和恢复受理

在连接目标业务库的私有运维环境中操作。先核对 `task_submission_freezes` 中已有的冻结，只解除本次发布设置的冻结。`--model` 使用目录中的逻辑模型名或其[公开别名](../../maas_platform/model_ids.py)，例如 `ocr.default` 和 `PP-OCRv4` 指向同一条记录。

冻结前先用目录中的逻辑模型名检查未确认活动。下例检查文档模型。命中 `UNKNOWN` 时先核对记录再安排窗口。[GPUStack 原生路由的留档规则](../../maas_platform/migrations/024_record_only_unknown.sql)会阻止把已留档的 `UNKNOWN` 改成完成。即使并发额度已经释放，这些记录也会阻止该模型解冻，等待不会将它们清除。

```sql
SELECT 'sync' AS kind, count(*) FROM sync_activity
WHERE model = 'document.unlimited-ocr-2' AND state = 'UNKNOWN'
UNION ALL
SELECT 'async', count(*) FROM backend_activity b JOIN tasks t ON t.id = b.task_id
WHERE t.model = 'document.unlimited-ocr-2' AND b.state = 'UNKNOWN';
```

1. 冻结新受理，保持执行器运行，让已受理任务继续完成。

   ```sh
   python -m maas_platform.task_submission freeze --model ocr.default
   ```

   通过鉴权和输入校验后，同项目原键重试相同请求仍返回 `200` 和原任务，同键换内容返回 `409 IDEMPOTENCY_CONFLICT`，新键返回 `503 MODEL_SUBMISSIONS_CLOSED`。标准任务入口和 OCR 快捷入口共用[项目内幂等规则](../../docs/api/README.md#幂等规则)。

2. 检查该模型是否已冻结并排空。命令只检查当前状态，未通过时不要开始切换。

   ```sh
   python -m maas_platform.task_submission check-drained --model ocr.default
   ```

   仍有 `QUEUED`、`RETRY_WAIT`、`RUNNING`、`CANCEL_REQUESTED` 任务，或同步、异步活动中仍有 `DISPATCHING`、`UNKNOWN` 时，检查失败。保留冻结，核对该模型的任务和执行记录。其他模型的未确认活动不计入这次检查。

3. 发布并验收后恢复受理。命令在同一事务内重新检查冻结和排空条件，通过后才删除该模型的冻结记录。

   ```sh
   python -m maas_platform.task_submission unfreeze --model ocr.default
   ```

共享派发的暂停与恢复由 `maas_platform.cli` 单独管理。需要重建共享角色时，参照[同库发布与回退手册](UNLIMITED-OCR-2-CONTROLLED-RELEASE.md)。[受理控制实现](../../maas_platform/task_submission.py)

## 跨库功能退役与回退

[Issue #123](https://github.com/WTaoGitHub/cybercafe-maas/issues/123) 分两个版本交付。部署前核对实际迁移记录及历史键归属，确认调用方不再重试旧库操作。旧库任务和收据仍归档在原库。

核对 API、执行器、容量观察器和运维工具所用镜像的完整模块及迁移清单。若基于旧镜像叠加文件，主动移除旧的 `task_cutover.py` 及残留字节码。在每个候选镜像里验证 `python -m maas_platform.task_submission --help` 可用、`maas_platform.task_cutover` 无法导入。第一阶段的所有镜像均不得包含迁移 `029`，第二阶段则都应包含它。

- **[第一阶段 6ac48f82](https://github.com/WTaoGitHub/cybercafe-maas/commit/6ac48f82f6b395eb3418d9c3c9e09836b615080e)** 移除跨库命令，业务代码停止读写 `task_external_keys`。曾经仅在旧库使用的键不再拦截新提交，带有效输入重用这些键可能再次推理和计量。当前库 `tasks` 中的幂等记录继续生效。此时旧表仍在，可回退至退役前的镜像。操作命令以正在运行的镜像版本为准，旧镜像参照[旧版同库发布手册](https://github.com/WTaoGitHub/cybercafe-maas/blob/3f9dba915d83836b7cd45e0b02f666f71cd24325/deploy/maas/UNLIMITED-OCR-2-CONTROLLED-RELEASE.md)。
- **[第二阶段 31698894](https://github.com/WTaoGitHub/cybercafe-maas/commit/316988943e3bca47009fdd9afcfd77e206b2479f)** 单独发布[迁移 `029`](../../maas_platform/migrations/029_retire_task_external_keys.sql)，仅删除 `task_external_keys`。API、执行器、容量观察器及维护命令均可在启动时执行迁移。首次运行此版本前，确保所有依赖旧表的进程已退出，备份旧表并保留已验收的第一阶段镜像。删表后回退到第一阶段，不能直接启动仍查询旧表的版本。保留当前业务库和制品卷中的新增数据。

2026-11-18 合并入口时的[代理和下游验证](../../results/maas-cutover-edge-20261118/REPORT.md)与[统一入口验收](../../results/maas-cutover-apply-20261118/REPORT.md#统一业务入口)仅记录当时的跨库行为。

## 隔离验证

在装有项目依赖、`requirements-document.txt` 和 pytest 的环境中，将 `MAAS_TEST_DATABASE_URL` 和 `MAAS_RESTORE_TEST_DATABASE_URL` 分别指向两个独立、可销毁、库名以 `_test` 结尾的 PostgreSQL 库。恢复目标库须为空。`MAAS_TEST_PG_BIN` 指向包含 `pg_dump` 和 `pg_restore` 的工具目录。

```sh
python -m pytest -q -rs tests/maas/test_submission_control.py \
  tests/maas/test_task_submission_integration.py tests/maas/test_url_tasks_integration.py
```

核对冻结期间的原键回执、新键拒绝、其他模型正常受理，以及备份恢复后的任务、收据和冻结状态。验证从 `027` 升级、再用第一阶段迁移清单启动时不会重建历史键表。检查恢复用例实际执行，缺少环境变量时可能跳过。
