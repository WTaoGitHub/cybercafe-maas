"""Sample one Basalt startup from inside a temporary GPUStack backend.

Run this file with --entrypoint locally to print the temporary entrypoint.
The backend's normal command must be the arguments to /opt/basalt/launch.
Requires Linux, Python 3, NVML, and Basalt's default engine.log location.
Use only on an isolated model without traffic. No inference is submitted.
"""
import ctypes as C
import os
from pathlib import Path
import re
import shlex
import signal
import subprocess
import sys
import time


def fields(path):
    try:
        return {p[0].rstrip(":"): int(p[1]) for p in map(str.split, path.read_text().splitlines())
                if len(p) > 1 and p[1].isdigit()}
    except OSError:
        return {}


def gpu_reader():
    nv = C.CDLL("libnvidia-ml.so.1")
    dev = C.c_void_p()
    if nv.nvmlInit_v2() or nv.nvmlDeviceGetHandleByIndex_v2(0, C.byref(dev)):
        raise RuntimeError("NVML initialization failed")

    def read():
        info = (C.c_ulonglong * 3)()
        if nv.nvmlDeviceGetMemoryInfo(dev, C.byref(info)):
            return -1
        return info[2] // 1024
    return read


def sample(gpu):
    mem = fields(Path("/proc/meminfo"))
    cg = fields(Path("/sys/fs/cgroup/memory.stat"))
    procs = [fields(d / "status") for d in Path("/proc").glob("[0-9]*") if d.name != str(os.getpid())]
    procs = [p for p in procs if p.get("Uid") == os.getuid()]
    return ([mem.get(k, -1) for k in "MemTotal MemAvailable MemFree Cached Shmem AnonPages SUnreclaim PageTables Mlocked Unevictable".split()]
            + [gpu()] + [sum(p.get(k, 0) for p in procs) for k in "RssAnon RssFile RssShmem VmLck VmPin Threads".split()]
            + [cg.get(k, -1024) // 1024 for k in "anon file shmem kernel pagetables slab_unreclaimable".split()])


EVENTS = ("RAM floor ", "expert cache auto:", "expert cache ", "elastic KV:", "FileExpertSource:",
          "resident RAM mode:", "RAM top-up:", "prompt path lends", "dense_i8:", "slots:",
          "auto:", "n-gram", "PLE ", "weights loaded", "CUDA0:", "prompt path:", "batch windows:")


def run():
    gpu = gpu_reader()
    start = time.monotonic()
    root = Path.home() / ".cache/basalt"
    offsets = {p: p.stat().st_size for p in root.glob("*/engine.log")}
    print("BMENV", os.getpid(), os.getenv("CUDA_MODULE_LOADING", "unset"), flush=True)
    print("BMS 0", *sample(gpu), flush=True)
    child = subprocess.Popen(["/opt/basalt/launch", *sys.argv[1:]], start_new_session=True)

    def stop(*_):
        try:
            os.killpg(child.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    print("BMPID", child.pid, flush=True)
    while child.poll() is None:
        now = time.monotonic() - start
        if now > 1200:
            stop()
            break
        ms = round(now * 1000)
        for path in root.glob("*/engine.log"):
            try:
                with path.open("rb") as f:
                    f.seek(offsets.get(path, 0))
                    for line in f:
                        if not line.endswith(b"\n"):
                            break
                        offsets[path] = f.tell()
                        msg = line.decode(errors="replace").strip()
                        msg = re.sub(r"^.*?basalt(?: generate| serve)?: ", "", msg)
                        if msg.startswith("PLE on"):
                            msg = "PLE on"
                        if msg.startswith(EVENTS) and "/" not in msg:
                            print("BME", ms, msg[:320], flush=True)
            except OSError:
                pass
        print("BMS", ms, *sample(gpu), flush=True)
        time.sleep(0.2 if now < 65 else 0.6)
    try:
        return child.wait(timeout=10)
    except subprocess.TimeoutExpired:
        os.killpg(child.pid, signal.SIGKILL)
        return child.wait()


if __name__ == "__main__":
    if sys.argv[1:] == ["--entrypoint"]:
        print(shlex.join(["python3", "-B", "-c", Path(__file__).read_text()]))
    else:
        sys.exit(run())
