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
