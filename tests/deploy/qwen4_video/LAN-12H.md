# Qwen4 公网与局域网多图压测运行说明

本包通过公网网关或 MaaS Chat 测试 Qwen4 的连续服务能力。默认 2 路并发、正式发压 12 小时。运行结束后直接用浏览器打开结果目录里的 `report.html`。每路发出一份视频标注请求，收到完整响应后立即取下一份。全程按编号循环使用同一批 15 个窗口，合计 738 图次。

## 运行前

解压到可写目录，在包含 `soak_chat.py` 的目录打开终端。客户端只需要 Python 3.10 或更高版本的标准库。Windows 可将命令里的 `python3` 换成 `py -3`。图片已经嵌入请求文件。

向管理员取得可信的 API 地址、网关目录中该模型的名称和有调用权限的 Key。每个就绪实例的 Chat 和 Responses 共用 2 路容量，公网网关还可能单独限流。实际推理会产生计量。长测期间保持机器唤醒、终端连接稳定。

## 选择入口

**公网地址请带上 `/v1`**。如果网关提供了额外的路径前缀，也一并保留。脚本不会探测其他路径或跟随重定向。

| `--base-url` 示例 | 实际 POST 路径 | 报告入口 |
|---|---|---|
| `https://gateway.example.com/v1` | `/v1/chat/completions` | Gateway Chat |
| `https://gateway.example.com/team/v1/` | `/team/v1/chat/completions` | Gateway Chat |
| `https://maas.example.com` 或 `https://maas.example.com/maas/v1` | `/maas/v1/chat/completions` | MaaS Chat |

网关应支持多图、JSON Schema、流式 Chat 和流尾用量统计。原始请求最大约 6.65 MB。建议先用单并发短测检查鉴权和响应格式。短测只覆盖开头的窗口，后续大窗口如果返回 HTTP 413，请让网关管理员核对请求体大小限制。

## 三种运行方式

**离线自检**只读本地输入，显示测试计划。预期 `windows=15`、`images=738`、`duration_s=43200`。按文件名数字顺序拼接请求的 SHA-256 应为 `13e56140e96bc4282acd4ecba973edadefea4a6612328ac630458733e11c234d`。文件发生变化时请重新解压原包。

```sh
python3 soak_chat.py
```

**短测**按并发数发送同等数量的请求。将示例地址换成管理员提供的 API 地址。按提示输入 Key，终端不回显。每次运行使用新的结果目录名。

```sh
python3 soak_chat.py --base-url https://gateway.example.com/v1 --concurrency 1 --smoke smoke-01
```

**正式压测**先完成一轮预热，然后重新从第一个窗口开始计时。以下示例持续发压 30 分钟。达到设定时长后停止发新请求，等待已发出的请求结束。总用时另含预热和收尾。

```sh
python3 soak_chat.py --base-url https://gateway.example.com/v1 --concurrency 2 --duration 30m --run run-01
```

| 参数 | 用法 |
|---|---|
| `--concurrency N` 或 `-c N` | 正整数，默认 2。控制客户端最多同时等待的请求数。提高并发不会改变服务端容量。 |
| `--duration` 或 `-d` | 正式发压时长，默认 `12h`。正整数加 `s`、`m` 或 `h`，如 `90s`、`30m`、`2h`。纯数字按秒计。可以离线预览，不能与 `--smoke` 同用。 |
| `--base-url` | 填上表中的 HTTPS 地址，也可填以 `/v1/chat/completions` 结尾的完整地址。不要包含凭据、查询参数或片段。客户端直连并校验证书，禁用代理。回环和受控同机容器 `http://maas-service:18831` 可使用 HTTP。 |
| `--model` | 网关目录名称不同且响应也返回该名称时，追加 `--model 目录中的名称`。默认 `Qwen4-35B-A3B-Lite-EDL`。请确认指向同一个 Q4_K_XL 部署。 |
| `--port` | 在控制机上使用回环入口时可以只传端口，默认 18830。与 `--base-url` 二选一。 |
| `--smoke 目录`、`--run 目录` | 二选一。两者都省略时仅做离线自检。脚本默认读取旁边的 `input/`，也兼容在脚本名后指定输入目录。 |

Key 也可从受保护的单行凭据文件重定向到标准输入。MaaS 默认发送原始文件，内部模型 ID 为 `qwen4-35b-a3b-ud-q4-k-xl`。网关入口或显式指定 `--model` 时，客户端在内存中替换请求的模型名，文件和测试集摘要保持不变。每个响应分片的模型名须与计划中的模型名一致。

## 查看结果

短测、正式压测和正常处理的提前停止都会自动生成独立中文报告 `report.html`。用浏览器打开即可查看、打印或另存为 PDF。报告仅含测试参数和汇总统计，可单独转交。预热期间停止时，报告会注明正式阶段尚未开始。

运行中查看结果目录中的 `formal.jsonl`，每个已完成的请求占一行。文件包含服务端请求 ID 和用量，请私下保留。客户端不保存 Key、图片或模型回答。程序化处理可读取 `formal.json`。

| 文件或字段 | 含义 |
|---|---|
| `plan.json` | 入口类型、测试集摘要、目标模型、并发与时长。结果中不记录入口地址。 |
| `warmup.jsonl`、`warmup.json` | 短测或预热的明细与汇总，独立于正式统计 |
| `complete`、`sent`、`passed`、`failed` | 阶段是否完成、发出数、协议成功数、失败数 |
| `elapsed_s`、`errors` | 阶段实际秒数及各类错误次数。分小时结果只计该时间段的发压时长。 |
| `windows_min`、`by_start_hour` | 每分钟成功窗数，分小时按发起时间归类。全程吞吐的分母包含收尾。 |
| `first_p95_s`、`latency_p95_s` | 从发起到第一段非空正文、到收到流结束标志的秒数。P95 取有效样本升序第 ⌈0.95N⌉ 项。 |
| `input_tokens`、`output_tokens` | 成功请求的输入和输出计量总数 |
| `length_stops`、`no_content` | 达到输出上限的次数、没有非空正文的次数。两者可重叠。无正文的请求不计入首字延迟，全部无正文时该延迟显示为 null。 |

**验收口径**为正式阶段 `complete=true` 且 `failed=0`。模型仍按原请求生成结构化标注。客户端只解析流式协议，不解析标注正文。标注顺序、格式、内容质量均不参与通过判定。正常返回 `stop` 或 `length`、收到 `[DONE]`、模型匹配且用量有效时，计为协议成功。

HTTP 错误、超时、断流、模型不匹配、用量缺失或无效会停止发新请求。Ctrl+C 或 SIGTERM 也会停止分发。客户端等待在途请求结束，提前退出时返回非零状态。MaaS 同步时限为 120 秒，客户端套接字超时为 135 秒。若出现 429，请核对可用并发额度。断流或超时后可凭服务端请求 ID 让管理员核对收据。客户端不会自动重试。

## 测试集来源

`input/` 内的 JSON 文件以原始零基索引命名，结果窗口号为索引加一。每秒抽取 4 帧，缩放至 768×432，上下各补 36 像素后编码为 JPEG。9 个完整窗各有 60 图，另有 6 个尾窗。循环素材可能命中图像缓存。

- 家务素材来自 WhissleAI 的 [Egocentric Activity Sample](https://huggingface.co/datasets/WhissleAI/egocentric-activity-sample/tree/4069ed2f644c2cc7d244a6060829c7f7f9ae251b)，按 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) 署名，详见包内 `wh.md`。
- 工厂素材来自 Build AI (2025) 的 Egocentric-10K，[Voxel51 选编](https://huggingface.co/datasets/Voxel51/Egocentric_10K_subset/tree/8a136de2d005a7041d80d2f78ac0478ce5f2fb54)，详见包内 `vox.md` 和 Apache 2.0 `LICENSE`。

包内 `sources.json` 列出各窗口的原片名和时间范围，`SHA256SUMS` 可用于逐文件核验。交接时请保留来源与许可，单独交付推理凭据。
