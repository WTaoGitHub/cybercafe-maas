# Unlimited-OCR-2 同库受控发布

这份手册适用于统一 `maas-core` 的文档契约升级。发布操作须在批准的窗口内执行。本次交接保留原任务库、制品卷、项目绑定和 GPUStack 逻辑模型路由。正常链路已通过发布前联调，原生网关故障重试、业务质量和峰值时效仍按设计中的验收项跟踪。[联调报告](../../results/unlimited-ocr-2/20261204-pre-release/REPORT.md) · [设计](../../docs/framework/UNLIMITED-OCR-2-PLAN.md#single-request-pdf)

## 备齐发布与回退制品

- 固定待发布源码、`linux/amd64` 镜像 ID、导出包校验值及目前在用的回退镜像。API、执行器、容量观察器作为同一组验收。用各自镜像和配置复核三个角色、库中已应用的迁移摘要、GPUStack 地址和有效容量策略摘要。
- 候选 catalog 只更新文档的 `revision` 和 `document_profile`。核对其他模型记录、逻辑路由、凭据授权、存储卷与待发布前一致。记录现行维护代次、文档冻结状态、容量快照时效与运维派发限额。已有冻结、暂停或限额由原持有人处置。
- 留存新旧客户入口配置。以 `render_private_consumer_nginx` 生成候选配置，使用客户代理实际镜像、用户和监听条件运行 `nginx -t`。验证候选的 PDF 上传限额为 90 MiB（94,371,840 字节），客户入口的认证、查询和下载行为符合原约束。[私有入口](CONTAINER-HTTP.md)
- 使用隔离数据库和合成文件完成正向及回退演练。验证新旧任务回执、结果和用量收据可读，冻结期间已受理文档可完成。核验包内旧镜像、旧 catalog 和旧客户入口配置能成套恢复。[共享核心手册](control-plane/stacks/maas-core/README.md)

## 冻结文档并排空

在当前 API 的受控运维环境中执行下列命令，模型名固定为 `document.unlimited-ocr-2`。

```sh
python -m maas_platform.task_cutover freeze --model document.unlimited-ocr-2
```

用已授权身份核对新文档任务键返回 `503 MODEL_SUBMISSIONS_CLOSED`，已受理的原键仍返回原任务。查询、下载、用量和其他模型业务继续使用原入口。保持旧执行器运行，等待该模型的 `QUEUED`、`RETRY_WAIT`、`RUNNING`、`CANCEL_REQUESTED` 归零。运行以下检查，核对该模型的任务、异步活动和同步探针。存在 `DISPATCHING` 或 `UNKNOWN` 时保持冻结并查原请求证据。[冻结及排空实现](../../maas_platform/task_cutover.py) · [历史切换验收](TASK-CUTOVER.md)

```sh
python - <<'PY'
from maas_platform.config import Settings
from maas_platform.db import Database
from maas_platform.task_cutover import TaskCutover

database = Database(Settings.from_env().database_url)
with database.transaction() as connection:
    connection.execute('SET TRANSACTION READ ONLY')
    TaskCutover.frozen_and_drained(connection, 'document.unlimited-ocr-2')
print('document_frozen_and_drained')
PY
```

待文档排空后进入短时共享维护。记录当前维护代次，使用 `python -m maas_platform.cli pause --reason "$WINDOW"` 取得本窗口暂停，再用 `drain-status` 观察共享在途收尾。其他模型的排队与重试记录继续保存在同一任务库。确认全组在途归零后才重建共享角色。

## 切换与开放

1. 从主机发布记录取得现行 `DB_ENV` 和 `DEPLOY_ENV`。核对发布包的 `SHA256SUMS`、候选及回退镜像 ID，再将候选 catalog 放入受控发布目录。对现行环境叠加一份只设置 `MAAS_BUSINESS_IMAGE` 和 `MAAS_CATALOG_PATH` 的候选环境文件，运行 `docker compose config --quiet`。复核三个业务角色的候选镜像和 catalog 挂载，保留原运维代理、数据库和存储卷。旧观察器退出后再启新观察器。验证新鲜容量快照、API 健康及单一执行器。若策略摘要变化，暂停且无在途时使用 `cli capacity-enforce` 激活匹配的新鲜快照。收到 `DISPATCH_LIMITS_ACTIVE` 时保持维护，核对原限额及其所有权。
2. 发布预先校验的客户入口配置。配置为单文件绑定时，原子替换后由 `maas-consumer-private.service` 重建该代理以重新挂载。等待新代理容器运行，核对它实际挂载的配置，再从获准的业务网桥确认客户入口可达、历史查询与授权正常。用 `cli resume` 运行登记模型的 GPUStack 恢复探针，通过后恢复共享派发。文档冻结仍由切换表管理。
3. 开放前确认当前授权仍符合受控范围。同库开放会恢复所有已授权项目的文档新提交。把下列 JSON 作为私有清单保存，文件权限为 `0600`，通过同库命令打开。空数组表示现有幂等键由原库继续保管。

```json
{"version":1,"model":"document.unlimited-ocr-2","keys":[]}
```

```sh
python -m maas_platform.task_cutover activate --model document.unlimited-ocr-2 \
  --manifest "$ACTIVATE_MANIFEST"
```

4. 用联调身份从客户入口提交少量 150 和 200 DPI 文档，核对最终路由、每次尝试一笔整份文档、页数及页序、结果下载和一张成功页收据。用合法 PDF 验证 94,371,840 字节上传成功、超 1 字节返回 413，核对默认档位和旧键重提的原任务。检查其他模型仍可用，容量快照新鲜，执行器与客户入口均健康。发布时记录旧新镜像、配置摘要、维护代次和已完成的实际检查。

## 回退

若受控验收失败，重新冻结文档新键并让候选执行器完成已受理文档。确认该模型四类未完成任务及未确认活动归零后取得共享暂停，排空在途。成套回切包内各角色旧镜像、旧 catalog 和旧入口配置。用匹配的观察器快照和探针恢复共享派发，再通过空键清单开放原文档契约。

回切后下载切换前后的代表性结果，核对原任务 ID、项目、页数和成功页收据。用旧契约范围内的新任务检查受理。发布期间产生的记录和制品继续由原库和原卷持有。若退回旧 PDF 上限，超出旧规格的未提交文件在原有效期内仍可下载，新任务按恢复后的规格处理。
