# MaaS 对外 API 文档（当前版本）

批量下线 VPC 前，可用运维接口查询在途数、分档降低派发上限并排空。测试环境已于 2026-11-30 发布。[运维 API 手册](DISPATCH-LIMITS.md) · [独立 OpenAPI 3.1](dispatch-limits.openapi.yaml)

运维专用的调节器全局暂停/恢复见[独立 OpenAPI](replica-regulator.openapi.yaml)和[操作说明](../framework/REPLICA-CONTROL-API.md)。此接口采用独立运维凭据，候选已实现但尚未部署，不属于客户推理 API。

> **2026-11-03 代码契约待部署**。OpenAPI 中的 `POST /maas/v1/ocr` 已改为异步提交，可选传入 `Idempotency-Key`，返回 202 或幂等复用 200。下文现网同步说明适用于切换前。详见[消费者接口](CONSUMER-OCR.md)。

> **2026-11-02已部署并完成真实OCR验收**：异步input.image支持artifact_id、image_base64、image_url三选一，兼容旧data_url/url别名。成功图片计量、两个用量查询、同步X-Usage-ID及异步metering已上线；当前PP-OCRv4的tokens实际为null/unavailable，不可据此按token收费。[发布记录](../../results/maas-ocr-release-20261102/REPORT.md)。

> **OpenAPI / Swagger 文档**覆盖 12 个客户操作，包括 [Responses](#34-responses) 和模型列表 `GET /maas/v1/models`。 [YAML](openapi.yaml) · [JSON](openapi.json) · [使用与校验说明](OPENAPI.md)

> 2026-12-15 新增三款 Qwen 的 Responses 试点，沿用已有项目凭据和用量查询。可调用的模型以该凭据的模型列表为准。

文档更新：2026-11-02；已发布ocr-metering-r2，保留8执行器及8/8执行额度，新增计量查询路径，原监听/网络规则保持。消费者兼容契约见[OCR对接](CONSUMER-OCR.md)，容量验证见[E3试点报告](../../results/maas-e3-completion-20261029/REPORT.md)。

**当前提供 Responses、文本 Chat、OCR、异步任务、文件、模型列表和用量查询。** 暂无文生图、音频、视频、批次或 ZIP 接口。

## 1. 接入信息

### 1.1 Base URL

**新 PC 同机 Docker 接入（方案 C）**使用 `http://maas-service:18831`。下游可保留自己的 Compose bridge 网络，使用新控制端登记的 Bearer 凭据。可用 `GET /maas/v1/models` 验证接入，无凭据预期 `401`，有效凭据预期 `200`。根路径和健康检查路径返回 `404`。自定义 bridge 已验证可以解析此名称，Docker 自带的默认 `bridge` 若无法解析，可使用管理员提供的方案 C 私网 IP。详见[新 PC 接入说明](../../deploy/maas/NEW-PC-ROLLOUT.md#方案-c-固定-http-消费者入口)。

```text
https://<管理员提供的私有访问地址>:<端口>
```

当前001 TLS监听回环18832，原HTTP监听回环18831，尚未开放公网。经批准的本地SSH转发后，TLS示例Base URL为 `https://127.0.0.1:18832`。127.0.0.1指调用进程所在主机/容器，不能直接填入远程消费者配置来访问001。

当前证书为自签证书，需导入管理员提供的公共证书并验证；不要禁用TLS校验。接入方不需要GPUStack管理员账号或宿主机root权限。

2026-10-27新增同机Docker专用HTTP入口：当前下游kc-e2e-aliyun-slave3网络（172.18.0.0/16）的容器使用 **http://172.18.0.1:18831**。该地址是001的Docker桥网关，不是容器自己的127.0.0.1；仅允许指定桥接来源，仍要求Bearer鉴权并沿用本文路径/限额。无需TLS证书，仅适用于该受控同机网络，不是公网Base URL。原回环HTTP/TLS不变；其他网络须独立配置，不能假设host.docker.internal自动可用。详见[接入与回退](../../deploy/maas/CONTAINER-HTTP.md)。

### 1.2 鉴权与项目

所有下述业务接口要求：

```http
Authorization: Bearer <registered_inference_api_key>
```

key须由管理员登记到MaaS credential/project/逻辑模型，并在GPUStack侧有效且有相应模型权限。仅有任意GPUStack key不够，不接受管理key替代客户key。

资源按project隔离：同project不同key可访问该project的已知task/artifact ID；跨project通常返回404。客户端 `X-Project`、`X-User-ID`等头不用于选择身份。模型提交/推理/能力查询另校验模型权限。

当前业务面向一个下游服务：最终用户、用户Key、用户限流、套餐和收费由下游负责；下游使用服务持有的已登记推理Key接入MaaS，不为每个最终用户复制一份MaaS绑定。`project`是MaaS的资源归属，不是GPUStack cluster或下游用户账号。多份服务Key可以绑定同一项目，额度共享，不按Key叠加；当前并未实现独立MaaS Key与GPUStack内部Key解耦。

项目及额度由管理员交付时告知，正常请求不需提交项目名。当前没有“我的项目/额度”查询接口。技术测试/维护探针可保留独立绑定，不自动合并既有project或迁移历史任务。[职责、额度与交付约定](../framework/SERVICE-ACCESS-POLICY.md)。

没有自助注册、客户key创建、客户额度查询或管理员HTTP业务接口。

### 1.3 通用约定

- JSON请求使用 `Content-Type: application/json`；文件上传是原始字节而非JSON/multipart。
- 当前私有Nginx只放行GET/POST及本文业务路径；仅任务详情支持 `usage_type` 与 `include_result` 查询参数，用量列表 `/maas/v1/usages` 支持时间范围/来源/模型/分页参数，两个单条用量查询端点不接受查询参数。路径和模型名大小写须按示例。
- 通常返回 `X-Request-ID: req_<随机值>`，由本系统生成；不会把客户端的同名头当作幂等键。请在支持请求中保留此ID。
- 时间字段为ISO8601带时区字符串；示例时间、识别文字、revision、耗时与节点都是格式示意。
- Nginx/TLS等入口错误可能不是本文JSON结构，客户端须先检查HTTP状态和Content-Type。

## 2. 接口列表

所有路径相对于Base URL，不需要再拼接一个额外 `/v1`。

| 方法 | 路径 | 成功状态 | 用途 |
|---|---|---:|---|
| POST | `/maas/v1/ocr` | 202/200 | 异步 OCR 任务提交；详见[契约](CONSUMER-OCR.md) |
| POST | `/maas/v1/chat/completions` | 200 | 同步文本 Chat 或单图 OCR。文本 Chat 支持 SSE。 |
| POST | `/maas/v1/responses` | 200 | 文本、Qwen4 多图及 JSON Schema 输出，支持流式返回。 |
| POST | `/maas/v1/artifacts` | 201 | 上传输入文件 |
| GET | `/maas/v1/artifacts/{ident}` | 200 | 下载同project的未过期输入或结果 |
| POST | `/maas/v1/tasks` | 202 / 200 | 新建异步任务 / 幂等复用 |
| GET | `/maas/v1/tasks/{ident}` | 200 | 查询已知任务 |
| POST | `/maas/v1/tasks/{ident}/cancel` | 200 | 取消或请求取消 |
| GET | `/maas/v1/models` | 200 | OpenAI 兼容的已授权模型列表 |
| GET | `/maas/v1/usages` | 200 | 按时间范围与游标分页查询最终用量收据 |
| GET | `/maas/v1/usages/{ident}` | 200 | 按计量 ID 查询单条最终用量收据 |
| GET | `/maas/v1/tasks/{ident}/usage` | 200 | 按任务 ID 查询单条最终用量收据 |

OpenAI 客户端可将 `base_url` 设为 `<MaaS 入口>/maas/v1`，使用现有 Bearer 凭据调用 `client.models.list()`。返回的 `data[].id` 是对外模型名，可直接用于该模型支持的推理接口。列表按 ID 排序，无匹配模型时返回 `{"object":"list","data":[]}`。每项的 `object` 为 `model`，`created` 为 GPUStack 提供的 Unix 秒时间戳，`owned_by` 为上游报告的所有者。

| 列表展示的模型 ID | 兼容的旧 ID |
|---|---|
| `PP-OCRv4` | `ocr.default` |
| `Unlimited-OCR-2` | `document.unlimited-ocr-2` |
| `OvisOCR3` | `ocr.ovisocr3` |
| `qwen3.5-9b-fp8` | — |
| `qwen4-35b-a3b-ud-q4-k-xl` | — |
| `qwen4-35b-a3b-ud-iq4-xs` | — |

名称区分大小写。两种写法共享原 Key 的授权、容量池和计量。异步任务及用量收据使用原逻辑 ID；同一异步请求换用另一种写法重试时，可沿用原幂等键。列表仅展示已授权且上游可用的模型。

## 3. 同步推理与 OCR

### 3.1 异步 OCR 快捷入口

`POST /maas/v1/ocr` 直接接收单张图片并返回任务。详见[消费者 OCR 契约](CONSUMER-OCR.md)。

### 3.2 同步 Chat 入口

通过 `POST /maas/v1/chat/completions` 发起同步 Chat OCR 请求，使用已登记的 Bearer 凭据。

请求体：

```json
{
  "model": "ocr.default",
  "stream": false,
  "messages": [
    {"role": "user", "content": [
      {"type": "image_url", "image_url": {"url": "data:image/png;base64,<BASE64_IMAGE>"}}
    ]}
  ]
}
```

| 字段 | 要求 |
|---|---|
| model | 必填，已授权的逻辑模型名 |
| stream | 省略视为false；只能false，不支持SSE |
| messages | 使用上例单张PNG/JPEG的base64 data URL结构 |

JPEG使用 `data:image/jpeg;base64,...`。`image_url.url`此处不支持远程HTTP图片地址。顶层image_base64、image_url、language、return_boxes不属于本节Chat契约；需要这些字段请使用[消费者兼容/ocr](CONSUMER-OCR.md)。prompt仍不属于OCR契约；后端忽略字段不代表支持其语义。

成功返回Chat completion envelope：

```json
{
  "id": "ocr-example",
  "object": "chat.completion",
  "created": 1792557600,
  "model": "<upstream-route-name>",
  "choices": [
    {"index": 0, "message": {"role": "assistant", "content": "{\"text\":\"示例文字\",\"lines\":[{\"box\":[[0,0],[100,0],[100,20],[0,20]],\"text\":\"示例文字\",\"score\":0.98}],\"elapsed_ms\":120.0,\"node\":\"GPU-node-identifier\"}"}, "finish_reason": "stop"}
  ]
}
```

`choices[0].message.content`是**JSON字符串**，需要第二次JSON解析，内容格式见第8节。网关可能重写响应model为上游路由名，不应依赖它回显ocr.default。OCR没有真实token用量，响应不承诺提供token usage。

同步请求等待OCR完成，无持久task ID、结果下载ID或同步幂等保证。超时/断连时后台可能已经执行，不能自动重发来“确认”。目前正式模型预算25秒，受控同步代码上限为 `min(model.max_runtime_s, 120)`；并非所有请求都可等待120秒。若模型当前仅剩1个有效并发槽位，同步请求会在执行预算外先等待下一个空位（默认最多3秒），超时仍未获得槽位时返回可重试 `429 SYNC_CAPACITY`。

### 3.3 同步文本 Chat

通过 `POST /maas/v1/chat/completions` 发送文本，使用获准访问该模型的 Bearer Key。

```json
{
  "model": "qwen3.5-9b-fp8",
  "messages": [{"role": "user", "content": "用一句话解释什么是显存。"}],
  "max_tokens": 64,
  "stream": false
}
```

- `messages` 支持 `system`、`user`、`assistant` 角色，至少有一条 `user` 消息。内容可用字符串或 `{"type":"text","text":"..."}` 组成的数组。
- `max_tokens` 或 `max_completion_tokens` 二选一。MaaS 接口接受 1–2048，默认 512。现役 Qwen 的总上下文为 2,048 token，展开聊天模板后的输入 token 与请求的输出上限之和须在此范围内。支持 `temperature`、`top_p` 和 `chat_template_kwargs.enable_thinking`，思考模式默认关闭。
- `qwen3.5-9b-fp8` 的流式和非流式文本请求均可传 `min_tokens`，取 0–2048 的整数，且须小于等于有效输出上限。例如，`"min_tokens": 180, "max_tokens": 256` 让引擎至少生成 180 个 token 后才允许自然结束。省略或传 0 时允许随时自然结束。思考 token 也计入生成长度。超时或断流可中断响应。字段类型或取值不符合要求时返回 `422 SYNC_INPUT`。
- 从 `choices[0].message.content` 读取回复。`usage` 返回上游原始 token 用量，`X-Usage-ID` 对应 MaaS 的最终收据，可通过 `/maas/v1/usages/{ident}` 获取。收据的 `tokens.status` 表示用量是否有有效上游报告。
- 按当前部署配置，`qwen3.5-9b-fp8` 每个就绪副本最多同时处理 20 笔同步请求，额度满时返回 `429 SYNC_CAPACITY`。发送后结果不明时返回 `503 UNKNOWN_BACKEND_ACTIVITY`，同步端点没有请求去重。

#### 流式响应

给纯文本请求设置 `"stream": true`。响应类型是 `text/event-stream`。客户端按 SSE 记录读取 `choices[0].delta.content`，并以 `data: [DONE]` 确认正常结束。传 `"stream_options":{"include_usage":true}` 时，完成标记前会返回一条 `choices: []` 的上游 token 用量分片。

MaaS 在收到上游结束标记后写入一笔最终用量收据，然后发送 `[DONE]`。流式响应头发出时收据尚未生成，用量核对可用 `GET /maas/v1/usages?source_type=sync&model=qwen3.5-9b-fp8` 配合时间范围。若结束标记前连接断开，MaaS 将未确认的尝试记录为 `UNKNOWN`。若连接仍可用，流中会返回 `error` 记录。出现断流后再次发送属于新请求。

### 3.4 Responses

`POST /maas/v1/responses` 支持无状态生成。使用 OpenAI Python SDK 时，把环境变量 `MAAS_URL` 设为入口根地址，`MAAS_API_KEY` 设为试点凭据。同步调用没有幂等保证，示例关闭自动重试以免断流后重复计量。

```python
import os
from openai import OpenAI

client = OpenAI(base_url=os.environ["MAAS_URL"].rstrip("/") + "/maas/v1",
                api_key=os.environ["MAAS_API_KEY"], max_retries=0)
args = dict(model="qwen3.5-9b-fp8", input="17 + 25 等于多少？只回答数字。", max_output_tokens=64)
result = client.responses.create(**args)
print(result.status, result.output_text, result.usage)
```

| 模型 | 输入与输出 | 单副本试点并发 | 最大输出 token 参数上限 |
|---|---|---:|---:|
| `qwen3.5-9b-fp8` | 纯文本 | 与 Chat 共用 20 路 | 2,048 |
| `qwen4-35b-a3b-ud-q4-k-xl` | 文本、多图、JSON Schema | 2 路 | 8,192 |
| `qwen4-35b-a3b-ud-iq4-xs` | 文本、多图、JSON Schema | 2 路 | 8,192 |

- 两款 Qwen4 的并发分别计算，每款上限为对应就绪实例数 × 2。各有一个就绪实例时，可同时提交每款两笔。流式与非流式共享该模型的额度。额度用尽时可能返回 `429 SYNC_CAPACITY`。
- **三款均由 MaaS 默认关闭思考**。9B 默认下发 `reasoning.effort=none`，可显式传 `reasoning={"effort": "low"}` 等开启。两款 Qwen4 下发 `chat_template_kwargs.enable_thinking=false`，当前部署拒绝开启。两种思考参数不能同时传。
- `input` 可用文本或消息数组。可传 `instructions`、`temperature`、`top_p` 和 `stream`，Qwen4 还可传 `seed`。`max_output_tokens` 默认 512，输入和输出合计仍受模型上下文限制。仅支持 `store=false`，省略时自动补齐。不支持工具、后台执行或按响应 ID 续聊。
- Qwen4 每次最多 60 张内嵌 JPEG 或 PNG，单张最多 2,000 万像素。解码后的文件合计最多 10 MiB，含编码开销的请求体最多 20 MiB。禁止远程取图。Schema 支持基本类型、对象属性、数组、枚举和长度等约束，限 64 KiB、12 层、512 个节点，不支持引用和正则。详见[字段校验](../../maas_platform/responses_connector.py)。

下面用两张本地 JPEG 请求结构化结果。设置 `stream=True` 后，按事件类型读正文与最终用量。

```python
import base64
import json
from pathlib import Path

parts = [{"type": "input_text", "text": "用一句话描述两张图的差异。"}]
for path in ("first.jpg", "second.jpg"):
    data = base64.b64encode(Path(path).read_bytes()).decode("ascii")
    parts.append({"type": "input_image", "image_url": "data:image/jpeg;base64," + data})
fmt = {"type": "json_schema", "name": "comparison", "strict": True,
       "schema": {"type": "object", "properties": {"difference": {"type": "string"}},
                  "required": ["difference"], "additionalProperties": False}}
with client.responses.create(model="qwen4-35b-a3b-ud-iq4-xs", stream=True,
                             input=[{"role": "user", "content": parts}],
                             text={"format": fmt}) as events:
    for event in events:
        if event.type == "response.output_text.delta":
            print(event.delta, end="", flush=True)
        elif event.type == "response.completed":
            print(json.loads(event.response.output_text), event.response.usage)
            break
        elif event.type in ("response.failed", "response.incomplete", "error"):
            raise RuntimeError(event.type)
    else:
        raise RuntimeError("未收到终态事件")
```

**收据与断流**　非流式只在 `status=completed` 时返回 `X-Usage-ID`，用 `GET /maas/v1/usages/{ident}` 查询。流式在发送 `response.completed` 前入账，不需等待 `[DONE]`。用 [用量列表](#用量列表分页与对账) 按 `source_type=sync`、模型和时间对账，按收据 ID 去重。9B 的 Chat 和 Responses 会同时出现。每次成功只记一笔输入与输出 token，图片、缓存和思考用量均已包含，不再累加。若上游用量缺失或无效，收据标为 `unavailable`。截断时可从 `incomplete` 响应查看实际用量，但没有成功收据。若终态前断流，先查收据确认是否已入账。

## 4. 文件上传与下载

### POST /maas/v1/artifacts

必需Authorization；图片OCR上传时Content-Type用image/png或image/jpeg，body为文件原始字节：

```http
POST /maas/v1/artifacts
Authorization: Bearer <key>
Content-Type: image/png

<raw PNG bytes>
```

201响应：

```json
{
  "id": "art_0123456789abcdef0123456789abcdef",
  "size": 12345,
  "sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
}
```

- size为字节数，sha256为上传字节哈希；响应不包含公开URL或expires_at。
- artifact层还允许text/plain、application/json、application/octet-stream，**不表示OCR能处理这些类型**；OCR执行要求PNG/JPEG。
- 文件须非空且不超过输入限额；上传阶段不是完整图片/模型输入有效性证明，后续推理仍可能拒绝。
- 上传没有幂等保证；同文件重传可产生新ID并占用存储。上传成功不自动创建任务。

### GET /maas/v1/artifacts/{ident}

返回原始文件内容，而非包裹在JSON中的下载URL。响应Content-Type为已登记媒体类型；异步OCR结果为application/json。同时设置：

```http
Cache-Control: no-store
Content-Disposition: attachment
```

仅同project可读。不存在/无权限通常404；已删除或TTL过期410/RESULT_EXPIRED（输入和结果都使用此错误码）；文件暂不可读503/ARTIFACT_UNAVAILABLE，完整性异常503/ARTIFACT_CORRUPT。没有承诺匿名、Range或长期有效的公开下载链接。

## 5. 异步任务提交

### POST /maas/v1/tasks

额外必需请求头：

```http
Idempotency-Key: client-business-request-001
```

请求体：

```json
{
  "model": "ocr.default",
  "input": {"image": {"artifact_id": "art_0123456789abcdef0123456789abcdef"}},
  "parameters": {},
  "timeout_seconds": 300,
  "max_attempts": 1
}
```

| 字段 | 必需 | 说明 |
|---|---|---|
| model | 是 | 非空逻辑模型名，最长128字符 |
| input | 是 | 单图模型使用 `input.image`，在 `artifact_id`、`image_base64` 和 `image_url` 中选一种。Unlimited-OCR-2 使用 `input.document`，在 `artifact_id`、`document_base64` 和 `document_url` 中选一种。 |
| parameters | 否 | 默认{}；新版 OCR 支持 `return_boxes`，默认 true |
| timeout_seconds | 否 | 1–3,600 秒，自受理起计时，包含排队、执行、重试与结果保存。PP-OCRv4 和 OvisOCR3 默认 120 秒，Unlimited-OCR-2 默认 900 秒。 |
| max_attempts | 否 | 适用于所有异步任务。每个任务默认最多尝试 2 次，可设为 1–3 次，包含首次尝试。 |

请求包络、模型输入和参数只接受声明的字段。内嵌文件支持严格的裸 Base64 或 data URL，URL 输入要求使用受限公开 HTTP(S) 地址。Unlimited-OCR-2 的内嵌或下载文件最多 10 MiB。PDF 通过 artifact 上传时最多 90 MiB。示例中的 300 秒是任务总期限，单次模型执行仍受模型预算限制。[文档输入说明](../../deploy/maas/DOCUMENT-OCR.md)

内嵌图片示例（已部署，无须预先上传）：

```json
{
  "model": "ocr.default",
  "input": {"image": {"image_base64": "data:image/png;base64,<完整图片base64>"}},
  "parameters": {},
  "timeout_seconds": 120,
  "max_attempts": 1
}
```

解码图片默认不超过10MiB及20MP；内部保存为artifact。幂等指纹使用原请求，重复提交不重复存图；不要将同次重试的输入来源或字段名换成其他形式。

新任务返回202；同project同幂等键且请求语义一致返回原任务200，两者都设置 `Location: /maas/v1/tasks/{id}`。响应中的 `status` 表示任务状态，`error` 为 `null` 或包含 `code` 和 `message` 的对象。兼容入口 `POST /maas/v1/ocr` 使用 `state` 与 `error_code`。

```json
{
  "id": "task_0123456789abcdef0123456789abcdef",
  "model": "ocr.default",
  "revision": "registered-ocr-revision",
  "status": "QUEUED",
  "attempts": 0,
  "result_artifact_id": null,
  "error": null,
  "deadline": "2026-10-21T11:05:00Z",
  "created_at": "2026-10-21T11:00:00Z",
  "updated_at": "2026-10-21T11:00:00Z"
}
```

202只表示持久接纳，不保证已经推理或最终成功。排队/存储超额、身份/输入错误会拒绝；维护暂停不一定拒绝异步提交，但会停止派发，排队仍消耗deadline。

### 幂等规则

- Idempotency-Key必需、1–128字符，作用域为project+key；不是body request_id或X-Request-ID。
- 同键、相同经schema归一化的请求返回原任务；同键不同内容409/IDEMPOTENCY_CONFLICT。建议始终保存并重发完全相同body。
- 新上传产生新artifact ID，属于不同请求内容；不能带新ID复用旧幂等键。
- 幂等复用返回当前任务状态，可能已经成功/失败/取消，不会重新推理。鉴权、模型目录、存储检查等前置条件仍可能拒绝请求，不能理解为无条件缓存命中。
- 提交响应丢失：用原键+原body重查；若已有task ID，优先直接GET。不要换键自动重做UNKNOWN相关失败。

## 6. 任务查询与取消

### GET /maas/v1/tasks/{ident}

任务详情响应设置 `Cache-Control: no-store`。轮询时只用 `status` 判断任务是否结束。`SUCCEEDED`、`FAILED` 和 `CANCELLED` 为终态。`FAILED` 时，`error` 说明任务失败的原因。`RETRY_WAIT` 时，`error` 可能携带上次尝试的错误，任务仍会等待重试。

成功 OCR 的 `result` 是结果文件中的 `outputs`，完整文件可用 `result_artifact_id` 下载。如果结果文件过期或不可读，`status` 保持 `SUCCEEDED`，`result` 为 `null`，`error` 说明读取失败的原因。建议每 1–2 秒轮询一次，并设置总等待时间。当前查询采用 HTTP 轮询。

只查状态时可传 `?include_result=false`。服务端跳过结果文件的读取与校验，`result` 固定为 `null`，同时保留任务状态、任务错误、用量和 `result_artifact_id`。省略参数时默认返回内联结果。

`input_artifact` 和 `result_artifact` 是文件生命周期摘要，包含文件 `id`、`expires_at`、`deleted_at` 和 `status`。没有关联文件时，对应摘要为 `null`。`AVAILABLE` 表示未到期且未登记清理，`EXPIRED` 表示已到期、尚未登记清理，`DELETED` 表示已登记清理。关联元数据无法确认时为 `METADATA_UNAVAILABLE`，摘要中的 ID 和时间都为 `null`。这些状态只根据数据库元数据计算，即使 `include_result=false` 也会返回。文件是否可读、校验是否通过，以实际读取结果为准。

使用 `include_result=false` 轮询时，收到 `SUCCEEDED` 后根据 `result_artifact.status` 决定是否下载。文件在查询与下载之间仍可能过期，下载返回 `410/RESULT_EXPIRED` 时，任务仍然是成功终态。 [Python 轮询与下载示例](../handbooks/USER.md#python-轮询与下载示例)

| status | 含义 | 客户端处理 |
|---|---|---|
| QUEUED | 等待派发 | 等待，注意总deadline |
| RETRY_WAIT | 等待有限重试 | 等待，不另建重复任务 |
| RUNNING | 执行器已领取 | 继续查询 |
| CANCEL_REQUESTED | 已请求运行中取消 | 仍可能有后台GPU活动 |
| SUCCEEDED | 结果/成功事件已提交 | 停止轮询。使用已返回的 `result`，或检查 `result_artifact.status` 后下载 |
| FAILED | 失败终态 | 查看 error.code 和 error.message；不能一律重做 |
| CANCELLED | 取消终态 | 不代表任意历史远端活动均已确认结束 |

attempts为领取次数，不一定等于真实GPU执行次数；维护导致的未发送延后也可能影响观察值。普通HTTP GET成功200也可能表示所查任务已FAILED，应检查 status。

UNKNOWN不是任务查询的 status，而是内部远端活动状态；任务可能已FAILED，error.code 为 UNKNOWN_BACKEND_ACTIVITY，系统仍阻止新的推理。任务终态不是GPU已空闲证明。

### POST /maas/v1/tasks/{ident}/cancel

无需JSON body，200返回与提交接口相同的 `status` 和 `error` 字段。QUEUED/RETRY_WAIT转CANCELLED，RUNNING转CANCEL_REQUESTED，已有终态保留。重复取消不会新建任务。任务不存在或跨project返回404。

取消不保证立即终止GPU；客户端中止请求/停止轮询也不会自动取消任务。没有删除任务或手工重试API。

## 7. 模型列表与请求格式

通过 `GET /maas/v1/models` 获取当前凭据可见的模型。用返回的模型 ID 选择模型，异步输入和参数见 `POST /maas/v1/tasks` 的请求体 schema。 [OpenAPI 规范](openapi.yaml)

## 8. OCR结果字段

同步content第二次解析后，或异步结果的outputs中：

```json
{
  "text": "示例文字",
  "lines": [{"box": [[0,0],[100,0],[100,20],[0,20]], "text": "示例文字", "score": 0.98}],
  "elapsed_ms": 120.0,
  "node": "GPU-node-identifier"
}
```

text为合并文字；lines为行级文本/框/置信度，空文字图可返回空列表。score范围0–1，不是识别正确保证；box来自识别坐标，当前不提供文档结构或语义还原。node为后端节点/GPU标识，不是客户选择worker的参数。elapsed_ms是后端OCR测量值，不含整个异步排队，也不是计费GPU秒。

异步结果文件的基础字段如下。OCR 用量收据见结果文件的 `metering` 字段。[完整下载响应示例](openapi.yaml)

```json
{
  "outputs": {"text": "", "lines": [], "elapsed_ms": 120.0, "node": "GPU-node-identifier"},
  "model_revision": "registered-ocr-revision",
  "attempt": 1
}
```

上例为无文字结果的字段示意。三类接口的结果结构不同：

| 接口 | 解析方式 | 行字段 |
|---|---|---|
| /ocr、/maas/v1/ocr | 直接读取响应JSON的lines | text、可选confidence/polygon |
| `/maas/v1/chat/completions` | 将choices[0].message.content再次JSON解析 | text、score、box |
| 异步结果artifact | 下载JSON并读取outputs.lines | text、score、box |

confidence/polygon是兼容同步门面的转换字段，不会改变原Chat及异步结果。当前没有文生图data数组或检测语言字段。

## 9. 限制、保留与失败语义

下表限额按2026-11-02部署更新；单次模型预算取当前登记目录。部署配置可以调整，不构成吞吐/SLA承诺；模板和代码默认值可能与现部署不同。

| 项目 | 当前值/行为 |
|---|---|
| 上传输入 | 默认10MiB；OCR只支持PNG/JPEG，后端解码上限2000万像素 |
| 同步JSON | /ocr、/v1/ocr、Chat 和 Responses 默认 20 MiB（含 base64 开销）。内嵌任务 JSON 默认 20 MiB，artifact 引用及其他非上传 POST 默认 64 KiB |
| Nginx请求体 | 20MiB；各层更小的有效限制优先 |
| 上游输出/保存结果 | 默认20MiB |
| 并发 | 当前全局8、每project8，同步/异步共享；当前8个单任务执行器。代码默认仍为全局2/项目1，不随执行器数自动调整 |
| 等待队列 | 当前全局25、每project25；统计QUEUED/RETRY_WAIT，满额新任务429/QUEUE_FULL |
| 存储 | 当前全局10GiB、每project4GiB未删除artifact元数据字节 |
| 输入TTL | 默认上传起24小时；活动任务引用期间清理保护 |
| 结果TTL | 默认结果创建起24小时，过期下载410 |

Unlimited-OCR-2 的原始 PDF 上传使用独立的 90 MiB（94,371,840 字节）上限，具体生效版本见[文档 OCR 接入说明](../../deploy/maas/DOCUMENT-OCR.md#当前运行与回退)。

单个项目的有效上限取全局/项目两者较小值，当前为最多4个执行槽、100个等待任务和2GiB已登记artifact。其他项目也共享全局额度，项目上限不是保底资源。每项目额度当前是统一配置，尚无按项目单独定制的政策表。执行槽统计异步RUNNING/CANCEL_REQUESTED与同步DISPATCHING；排队时间计入任务总deadline。异步202是持久受理，不代表已开始或已结束执行。

活动任务可继续读取已过上传TTL但被引用保护的输入；客户下载接口仍按TTL判断，不能据此认为输入永久可下载。任务记录和结果TTL分开：任务SUCCEEDED不保证24小时后结果仍存在。没有公开删除artifact接口，未引用上传等待TTL清理。

受控维护或任一UNKNOWN会阻止新的推理；不会因此删除已有结果。当前全局维护，不能承诺按worker局部继续服务。MaaS客户端/Nginx不做推理重试，但GPUStack网关可尝试多个副本；不承诺网络推理恰好一次。

## 10. 错误格式与处理

常规业务错误：

```json
{
  "error": {
    "code": "SYNC_CAPACITY",
    "message": "Synchronous admission capacity reached",
    "retryable": true,
    "request_id": "req_example"
  }
}
```

| HTTP/代码 | 含义 |
|---|---|
| 400 IDEMPOTENCY_REQUIRED | 未提供有效异步幂等键 |
| 401 UNAUTHENTICATED | 缺少或未登记key |
| 403 AUTH_DENIED / AUTH_REVOKED / MODEL_FORBIDDEN | 上游拒绝、撤销或模型无权限 |
| 404 NOT_FOUND / INPUT_NOT_FOUND / MODEL_NOT_FOUND | 资源/有效输入/模型不存在或不可访问 |
| 409 IDEMPOTENCY_CONFLICT / MODEL_REVISION_CHANGED | 幂等内容冲突或固定版本变更 |
| 410 RESULT_EXPIRED | 输入/结果已到期或删除 |
| 413 INPUT_SIZE / REQUEST_SIZE / IMAGE_PIXELS | 上传、JSON、解码字节或兼容OCR像素超限 |
| 415 MEDIA_TYPE / IMAGE_FORMAT | 上传媒体类型不允许或兼容OCR格式不支持 |
| 422 INPUT_INVALID / SYNC_INPUT / SYNC_UNSUPPORTED | schema错误、同步格式或模型不支持 |
| 422 IMAGE_BASE64 / IMAGE_INVALID | 兼容OCR的base64或PNG/JPEG内容无效 |
| 422 IMAGE_URL_NOT_ALLOWED / IMAGE_URL_REDIRECT / IMAGE_FETCH_FAILED / IMAGE_ENCODING | 图片URL受限、重定向、下载失败或HTTP压缩不支持 |
| 408 IMAGE_FETCH_TIMEOUT | 兼容OCR输入准备超时，未发送推理 |
| 429 SYNC_CAPACITY / QUEUE_FULL / STORAGE_QUOTA | 并发（单槽模式可能在等待默认3秒后返回）、等待队列或存储额度不足 |
| 503 MAINTENANCE_PAUSED / BACKEND_QUARANTINED | 同步准入暂停或未知执行隔离 |
| 503 UNKNOWN_BACKEND_ACTIVITY | 同步远端完成未确认，不能盲目重发 |
| 503 AUTH_UNAVAILABLE / BINDING_INVALID / STORAGE_FULL / SERVICE_UNAVAILABLE | 鉴权、配置、磁盘或内部服务不可用 |
| 502 OUTPUT_INVALID / OUTPUT_SIZE / OUTPUT_ENCODING | 同步上游响应格式/大小/编码异常 |

PREFLIGHT_STALE、PREFLIGHT_UNAVAILABLE属于已退役基线，当前正常推理路径不依赖这些门禁。

此表为常见错误，不是穷举。同步UPSTREAM_REJECTED可能保留被认可的上游4xx；某些版本/网关校验还有专用代码。异步执行失败通常体现在查询所得 error.code，而不是查询HTTP直接返回上述错误状态。

retryable表示错误类型的建议，不是无限重试许可。同步发送结果不明请保留关联信息并联系运维；异步仅用原Idempotency-Key+原body确认接纳，已知任务优先GET。没有通用Retry-After承诺或自动跨渠道切换。

## 11. 计量及非客户接口

每个成功的异步任务或同步请求记录一次用量，维护探针不计。同步客户端重发可能新增成功事件。文本 Chat 和 Responses 按上游实际报告记录 token，MaaS 不执行商业扣款。

以下不属于本文对外业务接口：

- API私有18830的 `/healthz`、`/docs`、`/openapi.json`：Nginx业务入口未放行；health仅检查API/DB。
- GPUStack原生 `/v1/models`、管理UI/Playground、worker `/ocr`与 `/health`：内部管理/诊断路径，不受本文客户契约保证。
- 私有CLI、metrics/alerts文件、维护/备份工具：无客户HTTP路由。
- `/images/generations`：尚未实现；`/ocr`与`/maas/v1/ocr`已上线，协议边界见[消费者API分析](../framework/CONSUMER-API-GAP.md)。

更完整的可执行Python调用示例见 [普通用户手册](../handbooks/USER.md)；密钥开通见 [管理员手册](../handbooks/ADMIN.md)。

消费者 OCR 的同步请求字段见独立契约。 [消费者 OCR 契约](CONSUMER-OCR.md)

### OvisOCR3 异步任务补充说明

`OvisOCR3`（逻辑名 `ocr.ovisocr3`）通过 `POST /maas/v1/tasks` 暴露单图多模态能力（不使用 `POST /maas/v1/ocr` 快捷入口）：

- `input`：`image` 支持 `artifact_id`、`image_base64`、`image_url` 三选一；可选 `prompt`（1–8000 字符，禁止纯空白，省略时执行默认纯文本 OCR）。
- `parameters`（均可选，未声明字段返回 422）：
  - `max_tokens`：整数 `1..8192`，默认 `4096`（转发上游时映射为 `max_completion_tokens`）。
  - `temperature`：数值 `0.0..1.0`，默认 `0.0`。
  - `response_format`：支持 `{"type":"text"}`、`{"type":"json_object"}` 或 `{"type":"json_schema","json_schema":{"name":"...","schema":{...},"strict":true}}`（其中 `json_schema` 序列化后不超过 16384 字节）。`enable_thinking` 固定关闭，不对外开放。
- 任务成功后，`result` 和下载文件中的 `outputs` 为 `{"text": "..."}`。
- 用量与计费口径：
  - `GET /maas/v1/tasks/{id}` 省略 `usage_type` 时默认返回完整最终收据（`OCRUsage`，同时包含 `successful_images`、真实 `tokens` 以及去重 `id`），与 `GET /maas/v1/tasks/{id}/usage` 一致；若需在轮询时仅取单维度摘要，可传 `?usage_type=images` 或 `?usage_type=tokens`（返回 `{"input_tokens": ..., "output_tokens": ...}`）。
  - `input_tokens` 已包含图片编码后的视觉 token 与 `prompt` token；截断（`finish_reason="length"`）等失败任务不产生收据；收据中的 `model` 字段统一记录规范逻辑名 `ocr.ovisocr3`。
  - 因支持自定义 `prompt` 与最高 `8192` 的 `max_tokens`，单图 token 消耗差异较大，建议下游按 `tokens` 计费（或在下游侧约束用户可用的 `max_tokens`）。

```json
{
  "model": "OvisOCR3",
  "input": {
    "image": { "image_url": "https://example.com/invoice.png" },
    "prompt": "提取发票号码、开票日期和总金额，返回 JSON。"
  },
  "parameters": {
    "max_tokens": 2048,
    "temperature": 0,
    "response_format": { "type": "json_object" }
  },
  "timeout_seconds": 120,
  "max_attempts": 1
}
```

## 12. 可选择的端到端验收

当前接口可使用[模块化E2E框架](../../e2e/README.md)回归，支持按case_id、模块、label筛选和全目录执行，输出JSON/JUnit/Markdown。真实推理和数据写入需显式启用；测试沿用当前鉴权，不自动修改授权、维护或部署。详见[65项用例目录](../../e2e/CATALOG.md)。

## 计量查询（E16已上线）

- 新生成的异步 OCR 结果通过 `metering` 提供用量收据。历史文件可能仍含固定任务计数 `usage`。也可直接调用 `GET /maas/v1/tasks/{ident}/usage` 查询收据。
- 同步成功且符合单图OCR契约时响应头 `X-Usage-ID` 可用于 `GET /maas/v1/usages/{计量ID}` 查询；原 OCR/Chat 响应体不变。
- `successful_images`（单图）与 `successful_pages`（文档）为成功数量，`tokens` 只反映真实上游报告；未上报或无效时 `input_tokens` / `output_tokens` 为 `null` 且 `tokens.status=unavailable`，不代表 0 或免费。
- 结果文件过期不清理收据；账本表当前无自动 TTL。历史旧任务不补账，没有最终收据时返回 `404/USAGE_NOT_AVAILABLE`（`/tasks/{ident}/usage` 任务本身不存在时返回 `404/NOT_FOUND`）。跨 project 不可见。
- 同步没有持久幂等；重复成功推理会有新收据。如需对账或补齐同步请求响应丢失后的账目，请调用 `GET /maas/v1/usages` 按时间范围和游标分页拉取全部最终收据；`GET /maas/v1/usages/{ident}` 与 `GET /maas/v1/tasks/{ident}/usage` 始终返回完整收据，不再支持 `usage_type` 参数。

### 用量列表分页与对账

`GET /maas/v1/usages` 按入账时间与计量 ID 升序（`created_at ASC, id ASC`）返回当前 project 的最终收据，适合定时增量对账以及在同步调用断连丢失 `X-Usage-ID` 后补查：

- `start_time` / `end_time`：带时区偏移的 ISO-8601 时间（半开区间 `[start_time, end_time)`，`created_at >= start_time` 且 `created_at < end_time`）。
- `source_type`：可选 `task` 或 `sync`。
- `model`：可选模型过滤，支持对外模型名（如 `PP-OCRv4`、`OvisOCR3`、`Unlimited-OCR-2`）和规范逻辑名。
- `limit`：每页条数 `1..500`，默认 `100`。
- `cursor`：上一页返回的 `next_cursor`（与原过滤条件绑定，翻页须保持原过滤参数不变）。

```bash
curl -H "Authorization: Bearer ${MAAS_API_KEY}" \
  "${MAAS_BASE_URL}/maas/v1/usages?start_time=2026-12-08T00:00:00Z&end_time=2026-12-09T00:00:00Z&limit=100"
```

### 按计量类型查询（仅任务详情）

仅任务详情 `GET /maas/v1/tasks/{ident}` 支持 `usage_type` 可选参数（`images` / `pages` / `tokens`）；三个专用用量接口 `/maas/v1/usages`、`/maas/v1/usages/{ident}` 与 `/maas/v1/tasks/{ident}/usage` 始终返回完整收据（传入查询参数将拒绝）。

| 查询参数 | HTTP 200 `usage` 示例 |
| --- | --- |
| `usage_type=images` | `{"successful_images":1}` |
| `usage_type=pages` | `{"successful_pages":2}` |
| `usage_type=tokens` | `{"input_tokens":11,"output_tokens":22}` |

任务详情 `GET /maas/v1/tasks/{ident}` 省略 `usage_type` 时同样返回完整最终收据（单图模型为 `OCRUsage`，文档模型为 `DocumentUsage`，同时包含成功计数、真实 `tokens` 状态/数值与去重 `id`）；传入 `usage_type` 时只筛选嵌套的 `usage` 字段，任务状态和识别结果仍随详情返回。任务没有最终收据时，详情中的 `usage` 为 `null`。模型未报告有效 token 时指定 `usage_type=tokens` 返回 HTTP 422 和 `USAGE_TYPE_UNSUPPORTED`。

```bash
curl -H "Authorization: Bearer ${MAAS_API_KEY}" "${MAAS_BASE_URL}/maas/v1/tasks/task_example?usage_type=images"
curl -H "Authorization: Bearer ${MAAS_API_KEY}" "${MAAS_BASE_URL}/maas/v1/tasks/task_example?usage_type=tokens"
```

第一条请求的 `usage` 示例为 `{"successful_images":1}`。第二条在上游提供有效 token 用量时，`usage` 示例为 `{"input_tokens":11,"output_tokens":22}`。请用实际任务 ID 替换 `task_example`。
