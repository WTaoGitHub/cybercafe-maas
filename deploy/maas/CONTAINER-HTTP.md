# 同机 Docker 容器接入 MaaS HTTP

下游容器使用 `http://maas-service:18831` 和已登记的服务凭据。Nginx 只绑定控制机的指定私网地址，向本机回环地址上的 MaaS API 转发。客户入口、运维 HTTPS 和 [worker 网关](control-plane/stacks/worker-gateway/README.md) 分别管理。

## 网络与配置

- `maas-consumer-private.service` 负责启动和重启客户代理，依赖 Docker 和策略服务。[服务归属](control-plane/stacks/maas-core/services.yaml)
- `maas-consumer-private-policy.timer` 定时触发策略服务，刷新独立的 nftables 防火墙表。仅放行本机符合条件的 Docker 网桥，排除内部网络、`maas-backend` 和物理网卡。网络重建后等待一次成功刷新，具体范围见[固定 HTTP 消费者入口](NEW-PC-ROLLOUT.md#方案-c-固定-http-消费者入口)。
- 变更业务路径或上传限制时，使用 [`render_private_consumer_nginx`](../../maas_platform/container_ingress.py) 从 [Nginx 模板](edge.nginx.conf) 和实际私网地址生成候选配置。生成器只处理代理配置，来源限制仍依赖宿主机防火墙。

## 核对与回退

```sh
systemctl is-active maas-consumer-private.service maas-consumer-private-policy.timer
systemctl show -p Result maas-consumer-private-policy.service
```

发布前保留现役代理配置，使用实际代理镜像和监听条件执行 `nginx -t`。从允许的容器网络核对名称解析、带凭据访问成功和未授权请求被拒绝。从物理网络确认业务入口不可达，检查下游无法直连回环 API 和 GPUStack 后端。代理变更失败时恢复原配置，复验同一组访问限制。[核心服务与回退](control-plane/stacks/maas-core/README.md)

## 旧双机部署

2026-10-27 的 [001 入口验收](../../results/maas-container-http/REPORT.md) 使用 Docker 网关地址和逐网桥放行规则。该部署工具随 [#52](https://github.com/WTaoGitHub/cybercafe-maas/issues/52) 退役。新 PC 的安装、刷新和回退均不使用旧双机规则。
