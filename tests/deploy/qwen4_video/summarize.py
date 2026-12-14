"""Join GPUStack responses to Basalt-Ada server counters for a serial benchmark."""
import argparse
import csv
import json
import math
from pathlib import Path
import re
import statistics


def phases(lines):
    """Read just the ordered metrics. Reject incomplete or interleaved requests."""
    media = None
    progress = []
    for line in lines:
        if "[server] images=" in line:
            if media is not None:
                raise ValueError("Overlapping image requests")
            media = re.search(r"images=(\d+) videos=0 image_tokens=(\d+).*media_ms=([\d.]+)", line)
            if not media:
                raise ValueError("Missing vision metrics")
        if "s1 read " in line:
            mark = re.search(r"pp=(\d+)/(\d+) [\d.]+t/s (\d+)s", line)
            if mark:
                pos, total, seconds = map(int, mark.groups())
                if pos == total - 1:
                    progress.append(seconds)
        if "s1 done " in line:
            done = re.search(r"pp=(\d+)/(\d+)c +([\d.]+)s .*tg=(\d+) .*ttft=([\d.]+)s .*hit=([\d.]+)%", line)
            if not done or not media:
                raise ValueError("Expected one timed image request")
            yield (*media.groups(), *done.groups(), progress[0] if progress else None)
            media, progress = None, []
    if media:
        raise ValueError("Unfinished request")


def join(row, event):
    images, image_tokens, media_ms, prompt, cache, pp, output, ttft, hit, mark = event
    t, u = row["timings"], row["usage"]
    if not (int(images) == row["frames"] and int(prompt) == u["prompt_tokens"] == t["prompt_n"]
            and int(output) == u["completion_tokens"] == t["predicted_n"]
            and abs(float(pp) - t["prompt_ms"]/1000) < .11):
        raise ValueError(f"Counter mismatch for request {row['index']}")
    if (int(cache) or row["thinking"] or t["cache_n"]
            or u["prompt_tokens_details"]["cached_tokens"] or u["completion_tokens_details"]["reasoning_tokens"]):
        raise ValueError("Unexpected prompt reuse or reasoning")
    return dict(index=row["index"], frames=row["frames"], image_tokens=int(image_tokens),
                prompt_tokens=t["prompt_n"], cached_tokens=t["cache_n"], output_tokens=t["predicted_n"],
                media_ms=float(media_ms), prefill_ms=t["prompt_ms"], decode_ms=t["predicted_ms"],
                engine_ttft_s=float(ttft), client_ttft_s=round(row["first_s"], 5),
                client_s=round(row["client_s"], 5), observed_last_position_s=mark,
                expert_hit_pct=float(hit), proposed=t["draft_n"], accepted=t["draft_n_accepted"],
                segments=row["segments"], finish=row["finish"])


def main():
    p = argparse.ArgumentParser()
    p.add_argument("jsonl", type=Path)
    p.add_argument("events", type=Path, help="GPUStack server counters for only the measured requests")
    p.add_argument("csv", type=Path)
    args = p.parse_args()
    raw = [json.loads(line) for line in args.jsonl.read_text().splitlines()]
    events = list(phases(args.events.read_text().splitlines()))
    if not raw or len(raw) != len(events) or [r["index"] for r in raw] != list(range(len(raw))):
        p.error("Check request order and event count")
    rows = [join(r, event) for r, event in zip(raw, events)]
    with args.csv.open("x", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)

    def total(key):
        return sum(r[key] for r in rows)

    print("requests", len(rows), "batch_s", round(raw[-1]["end"] - raw[0]["begin"], 3))
    print("prefill_tps", total("prompt_tokens")*1000/total("prefill_ms"))
    print("decode_tps", total("output_tokens")*1000/total("decode_ms"))
    print("acceptance", total("accepted")/total("proposed") if total("proposed") else None)
    print("10 segments", sum(r["segments"] == 10 for r in rows))
    print("stop", sum(r["finish"] == "stop" for r in rows))
    print("metric count sum mean p50 p95")
    for k in list(rows[0])[1:-1]:
        values = sorted(r[k] for r in rows if r[k] is not None)
        if values:
            print(k, len(values), round(sum(values), 3), round(statistics.mean(values), 3),
                  statistics.median(values), values[math.ceil(.95*len(values))-1])


if __name__ == "__main__":
    main()
