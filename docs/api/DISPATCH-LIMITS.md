# 运维 API · 批量下线 VPC 前收紧派发

计划下线一批 VPC 时，先降低全站或受影响模型池的派发并发，让已发请求自然收尾，再由管理员操作 VPC。全站额度和池额度同时生效。客户同步请求、异步任务领取和异步发送前复核共用这两层额度。[OpenAPI 3.1](dispatch-limits.openapi.yaml)

## 接入和操作

使用运维 TLS 入口，测试控制端本机为 `https://127.0.0.1:18832`。接口为 `GET /maas/ops/dispatch-limits` 和 `POST /maas/ops/dispatch-limits`。两者均要求专用 Bearer。在控制端，授权运维人员可从 `/srv/cybercafe-maas/control/operator/dispatch-limits.key` 读取密钥。客户端应验证部署证书。以下示例在控制端执行，通过标准输入传递鉴权头。

```sh
control=/srv/cybercafe-maas/control
url=https://127.0.0.1:18832/maas/ops/dispatch-limits
dispatch_limits() {
  { printf 'Authorization: Bearer '; cat "$control/operator/dispatch-limits.key"; } |
    curl --silent --show-error --fail-with-body --cacert "$control/tls/server.crt" \
      --header @- "$@" "$url"
}
dispatch_limits
dispatch_limits --json '{"pool":"ocr.default","limit":4}'
dispatch_limits --json '{"limit":6}'
```

先用 GET 核对 `ready_policy_active`、`fresh_budget` 和 `pools` 中的池名。POST 返回更新后的全量状态。按业务规模可以多次下调；若额度从 80 降到 10，已有 80 笔仍可收尾，占用降至 10 以下才有空位补入。动态快照继续更新，就绪数降低仍会收紧额度，人工上限由 PostgreSQL 保存直到运维修改或解除。

GET 和 POST 响应的 `in_flight_by_model` 按模型统计在途请求，两款 [Qwen 模型](README.md#qwen-模型-id)使用对外 ID 作为键。派发池名保持不变，设置 `pool` 时请使用 `pools` 中的键。

| 运维意图 | POST 请求体 | 回读检查 |
| --- | --- | --- |
| 全站继续承接少量流量 | `{"limit":6}` | 全站 `effective_limit` 最大为 6 |
| 排空一个模型池 | `{"pool":"ocr.default","limit":0}` | 等该池 `in_flight` 降至 0 |
| 排空全站 | `{"limit":0}` | 等全站 `in_flight` 降至 0 |
| 解除池上限 | `{"pool":"ocr.default","limit":null}` | 该池 `operator_limit` 为 null |
| 解除全站上限 | `{"limit":null}` | 全站 `operator_limit` 为 null，并核对各池设置 |

每个池的 `ready_slots_per_replica` 是快照中的单副本额度，`raw_total` 等于就绪副本数乘以单副本额度。旧快照缺少这两个字段或没有可用的新鲜快照时，对应字段返回 `null`。维护暂停时，`effective_limit` 为 0，新鲜快照仍可显示原始额度。

`effective_limit` 是该层的额度。同步预留、其他层的额度和当前占用仍影响实际准入。全站和池各自解除。已失联且记录为 `UNKNOWN` 的尝试可追溯，远端是否结束仍未知；它们已退出 `in_flight`。未获发送授权的异步任务继续排队，符合条件的重试也需重新申请额度。队列配额和截止时间继续生效。

## 测试环境验收 · 2026-11-30

API 与执行器已发布 `dc4f042`，迁移 025 已应用。经 TLS 入口实测，`ocr.default` 从 5 降至 4、全站从 8 降至 6，两进程回读一致。解除两项上限后全站恢复为 8，在途为 0；原有的一笔同步 UNKNOWN 保留。缺少凭据或使用客户推理凭据访问运维接口均返回 401，授权的模型能力查询返回 200。本次执行的是控制端发布和在线限额验证。[Issue #89](https://github.com/WTaoGitHub/cybercafe-maas/issues/89)
