"""Join a serial Responses run to the corresponding Basalt-Ada summary lines from GPUStack."""
import argparse
import csv
import json
from pathlib import Path
import re
from statistics import mean

MEDIA = re.compile(r"images=(\d+) videos=0 image_tokens=(\d+) vision_mode=dynamic media_ms=([\d.]+)")
DONE = re.compile(r"s1 done +pp=(\d+)/(\d+)c +[\d.]+s ([\d.]+)t/s +tg=(\d+) ([\d.]+)t/s "
                  r"acc=([\d.]+)% dl=([\d.]+) +ttft=([\d.]+)s +end=stop +hit=([\d.]+)%")


def join(rows, lines):
    events = [s for s in lines if "[server] images=" in s or "[server] s1 done" in s]
    if not rows or len(events) != 2*len(rows):
        raise ValueError("Select just the measured image/done pairs")
    for i, r in enumerate(rows):
        media = MEDIA.search(events[i*2])
        done = DONE.search(events[i*2+1])
        if not media or not done:
            raise ValueError("Unexpected log format or interleaved request")
        images, img_tokens, media_ms = media.groups()
        pp, cache, pp_rate, tg, tg_rate, acc, dl, ttft, hit = done.groups()
        if (r["index"] != rows[0]["index"]+i or int(images) != r.get("request_images", 60)
                or int(pp) != r["input_tokens"]
                or int(tg) != r["output_tokens"] or int(cache) or r["cached"] or r["thinking"]):
            raise ValueError("Check order, counts, reasoning and cache status")
        yield dict(r, images=int(images), image_tokens=int(img_tokens), media_ms=float(media_ms),
                   prefill_tps=float(pp_rate), decode_tps=float(tg_rate), acceptance_pct=float(acc),
                   tokens_per_window=float(dl), engine_ttft_s=float(ttft), expert_hit_pct=float(hit))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("metrics", type=Path)
    p.add_argument("events", type=Path)
    p.add_argument("output", type=Path)
    args = p.parse_args()
    rows = list(join([json.loads(s) for s in args.metrics.read_text().splitlines()],
                     args.events.read_text().splitlines()))
    with args.output.open("x") as out:
        writer = csv.DictWriter(out, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    for group in (rows, rows[1:]):
        if group:
            print("n", len(group))
            for k in ("input_tokens", "output_tokens", "media_ms", "prefill_tps", "decode_tps",
                      "engine_ttft_s", "first_s", "client_s", "nfs_read_bytes", "acceptance_pct",
                      "expert_hit_pct", "tokens_per_window"):
                print(k, round(mean(r[k] for r in group), 4))


if __name__ == "__main__":
    main()
