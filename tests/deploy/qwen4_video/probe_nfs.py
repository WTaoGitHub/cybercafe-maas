"""Correlate serial GPUStack probes with the Linux NFS server's aggregate read counter."""
import argparse
import json
import os
from pathlib import Path
import threading
import time
from urllib.parse import urlsplit

import requests

import bench


def read_bytes():
    for line in Path("/proc/net/rpc/nfsd").read_text().splitlines():
        if line.startswith("io "):
            return int(line.split()[1])
    raise RuntimeError("No NFS server io counter")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("trace", type=Path)
    parser.add_argument("--index", type=int, default=23)
    args = parser.parse_args()
    clips = json.loads((args.folder / "clips.json").read_text())
    clip = clips[args.index]
    endpoint = os.environ["GPUSTACK_URL"].rstrip("/") + "/v1/chat/completions"
    url = urlsplit(endpoint)
    if url.scheme != "https" and not (url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1")):
        parser.error("Use HTTPS or a loopback GPUStack endpoint")
    client = requests.Session()
    client.trust_env = False
    key = Path(os.environ["GPUSTACK_KEY_FILE"]).read_text().strip()
    client.headers.update({"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    start = time.monotonic()
    stop = threading.Event()

    def sample(f):
        while not stop.is_set():
            print(round(time.monotonic() - start, 3), read_bytes(), sep=",", file=f, flush=True)
            stop.wait(.5)

    read_bytes()
    with args.trace.open("x") as out:
        thread = threading.Thread(target=sample, args=(out,))
        thread.start()
        try:
            for n in (1000, 20500, 0):
                payload = bench.body(args.folder, clip, 64)
                if n:
                    payload["messages"][0]["content"] = "复述以下文字的前50个词：" + " sample"*n
                idle = read_bytes()
                time.sleep(4)
                before = read_bytes()
                t = time.monotonic() - start
                row = bench.measure(client, endpoint, payload)
                print(json.dumps(dict(text_repeats=n, begin=t, end=time.monotonic()-start,
                                      idle_bytes=before-idle, read_bytes=read_bytes()-before,
                                      first_s=row["first_s"], timings=row["timings"])), flush=True)
            time.sleep(4)
        finally:
            stop.set()
            thread.join()


if __name__ == "__main__":
    main()
