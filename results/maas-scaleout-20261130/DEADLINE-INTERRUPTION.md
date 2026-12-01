# #95 控制面中断恢复验收

2026-12-01。在生产控制机上复用当时运行的 API、executor 和 PostgreSQL 镜像。使用独立 Docker 网络、容器和数据库卷。通过同步入口的派发登记方法构造待收尾同步记录，通过测试 executor 领取并登记异步尝试，通过测试身份创建排队任务。故障窗口内没有客户请求或轮询。没有停止生产容器或 VPC。

| 独立故障 | 已确认停止至首次确认恢复 | 终态提交相对恢复确认 | 最终结果 |
|---|---:|---:|---|
| API 进程强杀，维护 executor 存活 | 7.803075 秒 | 提前 3.239018 秒 | 同步记录进入 UNKNOWN，outcome 为 UNKNOWN |
| 唯一测试 executor 进程强杀后替换 | 7.593213 秒 | 提前 0.011339 秒 | 已派发任务 FAILED / UNKNOWN_BACKEND_ACTIVITY |
| 独立 PostgreSQL 停止、原卷重启，维护 executor 存活 | 7.458826 秒 | 延后 0.148925 秒 | 排队任务 FAILED / DEADLINE_EXCEEDED |

恢复确认分别取 API 健康检查成功、替代 executor 初始化完成标记首次被读取、PostgreSQL 查询首次成功。终态取 PostgreSQL 事务提交时间。API 中断期间独立维护进程已完成收尾。替代 executor 在外部读到其就绪标记前已完成清账，11 毫秒是观测顺序。停止到恢复的窗口按外部确认点计算。

三项均确认活动记录清零、成功计量与回执均为零。测试容器、网络、数据库卷及脚本已移除。这轮以隔离进程和真实停启验证控制面恢复，配合此前使用正式 API 与 executor 的零副本和重试验收。

[Issue #95](https://github.com/WTaoGitHub/cybercafe-maas/issues/95)
