# Qwen3.5-9B-FP8 随机工单回放清单

[replay.json](replay.json) 记录了 2026-12-11 局域网 16、15、14 路对照使用的工单。三档回放同一组请求并保持顺序。复现需要本地模型测试目录下原始 150 笔的 `evalscope-random-20261211-b73e/requests-and-results.jsonl`。索引使用该文件从 1 起算的 `index` 字段。

| 工单组 | 笔数 | 选择与用途 |
|---|---:|---|
| warmup | 12 | 每档以 12 路并发独立暖机，与正式工单互斥。 |
| bounded | 48 | 上轮实测输入为 1,300–1,500 token，且 12、14、16、18、20 路的历史输出均为 200–256 token。 |
| strict | 23 | 在上述五档以及本轮 bounded 的 16、15 路中，每次均输出 256 token。于 bounded 的 14 路结果产生前冻结。 |

正式请求使用 `max_tokens=256`、温度 0、流式输出并关闭 thinking。180 token 是正式输出验收下限，模型可以提前自然结束。重跑时逐笔核对响应的实际输入和输出长度，并将全部正式请求计入吞吐、延迟及越界统计。

## 重建请求和验证顺序

在本清单所在目录执行下面的命令。将第一个参数替换为原始文件路径，第二个参数指定一个新的输出目录。程序会先核验全部 150 个请求的 SHA-256，再复核每条入选请求及三组 JSONL 的字节和顺序。哈希的输入为按原请求字段顺序、ASCII 转义及紧凑分隔符生成的 JSON，每行含结尾换行符。

```sh
python3 - /path/to/evalscope-random-20261211-b73e/requests-and-results.jsonl ./reconstructed <<'PY'
import hashlib
import json
import sys
from pathlib import Path

manifest = json.loads(Path("replay.json").read_text())
rows = [json.loads(line) for line in Path(sys.argv[1]).read_text().splitlines()]
assert [row["index"] for row in rows] == list(range(1, manifest["source_request_count"] + 1))

def sha(data):
    return hashlib.sha256(data).hexdigest()

def encode(request):
    return (json.dumps(request, ensure_ascii=True, separators=(",", ":")) + "\n").encode()

lines = {row["index"]: encode(row["request"]) for row in rows}
assert sha(b"".join(lines.values())) == manifest["source_requests_jsonl_sha256"]
for index, expected in manifest["request_line_sha256"].items():
    assert sha(lines[int(index)]) == expected
groups = {}
for name, group in manifest["groups"].items():
    groups[name] = b"".join(lines[i] for i in group["indices"])
    assert sha(groups[name]) == group["jsonl_sha256"]

out = Path(sys.argv[2])
out.mkdir()
for name, content in groups.items():
    (out / (name + ".jsonl")).write_bytes(content)
PY
```

使用 EvalScope 版本 `7214e2713595caed0a7b2461da24c3ecce29e781` 和模型相同的 tokenizer，通过 `line_by_line` 数据集先回放 `warmup.jsonl`，再回放相应正式组。正式参数为 `--number 48` 或 `--number 23`，`--parallel` 与当档 vLLM 最大序列数、MaaS 单副本额度一致。统计前缀缓存时，每档从冷启动开始，将暖机后的记录作为正式窗口起点。

## 新种子 15 路随机工单

[new_seed.py](new_seed.py) 在本地重建另一轮 15 路测试。暖机和正式各自重新设定 EvalScope 随机种子。生成器先从 `random` 数据集取候选，将每条消息套用现役 Qwen 聊天模板，关闭 thinking、添加生成提示，再按相同分词器计算输入长度。只接收 1,300–1,500 token 的候选。数量不足时继续取上游 `replacement_messages`，直到满足目标笔数。

| 阶段 | 随机种子 | 已检查候选 | 实际发出 | 归档输入范围 |
|---|---:|---:|---:|---:|
| 暖机 | 2026121189 | 15 | 15 | 1,302–1,481 |
| 正式 | 2026121115 | 151 | 150 | 1,302–1,500 |

正式候选第 62 笔输入长 1,502 token，筛除后由第 151 笔补足。EvalScope 的 OpenAI 插件在接受的消息上逐笔均匀抽取整数 `max_tokens`（180–256，两端包含），以温度 0 构造流式请求。种子控制本地工单生成；发给 MaaS 的请求体省略 `seed`。输出预算约束的是最大生成长度，实际输出长度由响应 `usage` 核验。

复现使用 EvalScope 提交 `7214e2713595caed0a7b2461da24c3ecce29e781` 的 Python 环境，本轮 NumPy、Transformers、Tokenizers、Jinja2 版本依次为 2.5.5、5.27.0、0.23.3、3.1.6。准备原模型的六个分词器及模板文件，并将 `EVALSCOPE_CHECKOUT` 和 `QWEN_TOKENIZER_PATH` 分别设为源码和分词器目录。在本清单目录执行下列命令，目标 JSONL 应为新路径。生成器会核对完整请求及发送顺序的 SHA-256，使用的两个参考值来自本地模型结果目录 `evalscope-random-newseed-20261211-8d37-15/issued-{warm,formal}.jsonl`。[上游 EvalScope 固定提交](https://github.com/modelscope/evalscope/tree/7214e2713595caed0a7b2461da24c3ecce29e781)

```sh
fixture_dir="$PWD"
test "$(git -C "$EVALSCOPE_CHECKOUT" rev-parse HEAD)" = 7214e2713595caed0a7b2461da24c3ecce29e781
(cd "$QWEN_TOKENIZER_PATH" && LC_ALL=C shasum -a 256 -c "$fixture_dir/tokenizer.sha256")
PYTHONPATH="$EVALSCOPE_CHECKOUT" python3 -B new_seed.py warm "$QWEN_TOKENIZER_PATH" --output warm-newseed.jsonl
PYTHONPATH="$EVALSCOPE_CHECKOUT" python3 -B new_seed.py formal "$QWEN_TOKENIZER_PATH" --output formal-newseed.jsonl
```
