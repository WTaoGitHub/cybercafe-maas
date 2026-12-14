# 在新环境部署 qwen3.5-9b-fp8

[跟踪 #129](https://github.com/WTaoGitHub/cybercafe-maas/issues/129) · 2026-12-14 从 GPUStack v2.2.3 管理 API 核对。交付范围为一个 GPUStack 纯文本推理服务。仅在目标环境创建缺失的后端和新模型，不更新、缩容或删除任何资源。

## 前置条件

- 已安装 GPUStack v2.2.3，目标 Docker 集群有 Ready 的 NVIDIA worker。源环境为 RTX 4080 SUPER 16 GB、驱动 580.95.05、CUDA 运行时 13.0。每副本申报 15 GiB 显存，保留自动选卡。新硬件须重验初始化、显存和并发。
- 将 [backend.yaml](backend.yaml) 的 `maas/qwen35-vllm` 镜像按原清单摘要提供给目标私仓，核对所有层、worker 的 TLS 信任和拉取权限。可共用可达的原仓库，跨仓复制需保持 digest。归档仅存镜像引用，不包含镜像层或仓库凭据。
- [model.yaml](model.yaml) 沿用 ModelScope 的 `RedHatAI/Qwen3.5-9B-FP8-dynamic`。确保目标有可用缓存或能联网获取该模型，并有足够磁盘。源配置未固定权重提交，仓库名无法保证字节一致。需要离线或严格复现时，先取得经核验的权重快照及校验清单，另行验证固定版本的离线部署。不能把源实例的缓存绝对路径当成新环境的模型来源。
- 操作机使用 Python 3.9+ 和 PyYAML（本地验证 6.0.3）。仅使用已审查的部署包。管理 API key 使用目标环境私有普通文件（权限 600），需要能读取目标集群、后端、模型、路由和目标，并在应用时创建后端、模型及路由。管理入口使用 HTTPS 或本机回环隧道。

## 预览和应用

在仓库根目录运行。先离线渲染两个 API 请求体，示例中的仓库和集群仅为占位。

```sh
python3 -B deploy/qwen3.5-9b-fp8/apply.py --registry registry.example:5000 --cluster-id 42
```

实际操作时将 `GPUSTACK_URL` 设置为目标源地址（不带 /v2），`GPUSTACK_API_KEY_FILE` 为目标管理密钥文件路径，`REGISTRY` 为仓库域名及可选端口，`CLUSTER_ID` 为新集群数字 ID。以下为 Bash / Zsh。

```sh
qwen_deploy=(python3 -B deploy/qwen3.5-9b-fp8/apply.py
  --url "$GPUSTACK_URL" --key-file "$GPUSTACK_API_KEY_FILE"
  --registry "$REGISTRY" --cluster-id "$CLUSTER_ID")
"${qwen_deploy[@]}"
```

确认目标环境、集群、仓库、可用 GPU 和访问策略。预览只查管理对象，不验证镜像层、下载链路或可用容量。以下命令会请求一个副本并立即创建认证路由，需在已授权的发布窗口运行。

```sh
"${qwen_deploy[@]}" --apply
```

脚本通过 `POST /v2/inference-backends` 注册缺失的自定义后端，再通过 `POST /v2/models` 提交模型。GPUStack 根据 `enable_model_route: true` 和 `access_policy: authed` 在创建模型时生成同名路由及指向新模型的权重 100 目标。无需迁移数字 ID，见 [GPUStack create_model](https://github.com/gpustack/gpustack/blob/v2.2.3/gpustack/routes/models.py#L633-L722)。

- `create` 表示预览有待创建的对象。`created` 表示创建后已回读配置。`matched` 表示配置匹配，重复执行不写入。仅有匹配的后端时可续建模型。
- 同名冲突、部分模型或路由缺失、版本不符均停止。两个 POST 之间没有跨请求事务。写入超时或中断后先重新预览，检查已有资源，避免盲目重发。回退时先停流排空，通过 GPUStack 仅撤销本次新增资源，保留共用后端。
- 再次运行不带 `--apply` 的预览，等待 `ready_replicas=1` 和 `target_state=active`。未就绪时查看 GPUStack 实例状态与日志。使用有权限的目标推理凭据通过 GPUStack `POST /v1/chat/completions` 发送下列请求，检查 HTTP 200、回答和 usage，匿名调用应被拒绝。重建副本后再次验证。

```json
{"model":"qwen3.5-9b-fp8","messages":[{"role":"user","content":"只回答中国首都的名字。"}],"stream":false,"max_tokens":32,"chat_template_kwargs":{"enable_thinking":false}}
```

## MaaS 接入与归档依据

源环境实例 164 回读为 running，模型 1/1，路由 active。实例 ID、端口、实际落卡和重启计数由 GPUStack 管理。源后端默认版本为 0.22.1-r1，部署明确指定 0.34.0-r2。新建后端只归档后者并设为默认，已有后端保留其他版本及默认值。保留原启动模板和模型参数的追加顺序，后者将上下文、序列上限和每轮 token 预算分别设为 2048、20、3072。固定 KV 缓存 1770 MiB、FP8，关闭前缀缓存。

源 MaaS 目录的 revision 仍为 `qwen3.5-9b-fp8-vllm-0.22.1-r1`。[新环境目录示例](catalog.example.json) 按实际选用的后端命名。上线时按实际发布物确定唯一 revision。将预览输出的 `maas_pool_candidate` 作为 `gpustack_ready` 策略的一个池，按目标环境实测调整每副本额度，未验收前保守设为 1。20 是源配置值。按[模型接入手册](../maas/MODEL-ONBOARDING.md#接入步骤)独立配置授权、同步额度、恢复探针和计量。脚本不改 MaaS，不复制身份或签发凭据。

本地验证运行 `python3 -B tests/test_qwen_deployment.py -v`，使用内存模拟管理 API。另已用源环境脱敏回读对象验证配置匹配。新环境下载、引擎启动、推理和容量仍待实机验收。
