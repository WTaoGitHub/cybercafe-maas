"""Single-stream video annotation through the GPUStack chat route. See README.md."""
import argparse
import base64
import json
import os
from pathlib import Path
import time
from urllib.parse import urlsplit

import requests

MODEL = "qwen4-35b-a3b-ud-q4-k-xl"
TASK = """你是视频数据标注员。以下 {n} 张图片是同一视频按时间先后排列的连续帧。请用中文根据实际画面生成详细的时序标注。将视频分成十段，每段按五帧划分，最后一段到末帧。逐段描述可见主体的位置、外观、动作变化、物体间的关系、背景、景别、运镜与光影。保持主体称呼一致，禁止推测画面外的声音、身份、想法或剧情。相邻画面没有变化时写明保持不变的具体细节，无需虚构动作。只输出合法 JSON 对象，不加 Markdown。字段为 summary（约80字的全片概括）和 segments（严格十个对象，每个包含 frames 帧号范围字符串、action 约55字、camera 约25字）。帧号从1开始。"""


def body(folder, clip, limit):
    parts = [{"type": "text", "text": TASK.format(n=clip["frames"])}]
    for i in range(clip["start"], clip["start"] + clip["frames"]):
        buf = (folder / clip["video"] / f"{i:03}.jpg").read_bytes()
        url = "data:image/jpeg;base64," + base64.b64encode(buf).decode()
        parts.append({"type": "image_url", "image_url": {"url": url}})
    return dict(model=MODEL, messages=[{"role": "user", "content": parts}],
                stream=True, stream_options={"include_usage": True},
                max_tokens=limit, temperature=0, chat_template_kwargs={"enable_thinking": False})


def measure(client, endpoint, payload):
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    start = time.perf_counter()
    first = finish = None
    timings, usage, chunks = {}, {}, []
    done = thinking = False
    with client.post(endpoint, data=encoded, stream=True, timeout=(10, 600)) as response:
        if not response.ok:
            raise RuntimeError(f"HTTP {response.status_code}: {response.text[:240]}")
        for line in response.iter_lines(chunk_size=1):
            if not line.startswith(b"data:"):
                continue
            value = line[5:].strip()
            if value == b"[DONE]":
                done = True
                break
            msg = json.loads(value)
            if msg.get("error"):
                raise RuntimeError(str(msg["error"])[:240])
            usage.update(msg.get("usage") or {})
            timings.update(msg.get("timings") or {})
            for choice in msg.get("choices", []):
                delta = choice.get("delta", {})
                thinking |= bool(delta.get("reasoning_content") or delta.get("reasoning"))
                if delta.get("content"):
                    if first is None:
                        first = time.perf_counter() - start
                    chunks.append(delta["content"])
                finish = choice.get("finish_reason") or finish
    elapsed = time.perf_counter() - start
    if not done or first is None or not usage or not finish:
        raise RuntimeError("Incomplete chat stream")
    try:
        result = json.loads("".join(chunks))
        segments = len(result.get("segments", [])) if isinstance(result, dict) else 0
    except (ValueError, TypeError):
        segments = -1
    return dict(client_s=elapsed, first_s=first, finish=finish, segments=segments,
                thinking=thinking, size=len(encoded), timings=timings, usage=usage)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("folder", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--start", type=int, default=0)
    p.add_argument("--count", type=int, default=150)
    p.add_argument("--limit", type=int, default=1200)
    args = p.parse_args()
    clips = json.loads((args.folder / "clips.json").read_text())
    assert 0 <= args.start < args.start + args.count <= len(clips)
    endpoint = os.environ["GPUSTACK_URL"].rstrip("/") + "/v1/chat/completions"
    url = urlsplit(endpoint)
    if url.scheme != "https" and not (url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1")):
        p.error("Use HTTPS or a loopback GPUStack endpoint")
    client = requests.Session()
    client.trust_env = False
    key = Path(os.environ["GPUSTACK_KEY_FILE"]).read_text().strip()
    client.headers.update({"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    with args.output.open("x") as out:
        for idx in range(args.start, args.start + args.count):
            clip = clips[idx]
            start = time.time()
            row = measure(client, endpoint, body(args.folder, clip, args.limit))
            row.update(clip, index=idx, begin=start, end=time.time())
            print(json.dumps(row), file=out, flush=True)
            print(idx, round(row["client_s"], 3), row["usage"]["prompt_tokens"],
                  row["usage"]["completion_tokens"], row["finish"], flush=True)
            if row["thinking"] or row["timings"].get("cache_n", 0) or row["usage"].get("prompt_tokens_details", {}).get("cached_tokens", 0):
                raise RuntimeError("Unexpected reasoning or prompt reuse")


if __name__ == "__main__":
    main()
