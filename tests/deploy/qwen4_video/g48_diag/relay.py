"""Forward selected Basalt messages and observer events to GPUStack instance logs."""

import os
import re
import time
from itertools import count
from pathlib import Path

root = Path.home() / ".cache/basalt"
events = Path(os.environ["G48_DIR"]) / "events"
offsets = {f: f.stat().st_size for f in root.glob("*/engine.log")}
numbers = count(1)
native = re.compile(
    r"FileExpertSource:|resident RAM mode:|elastic KV:|expert cache auto:|"
    r"a read lends cache slots|prompt chunks stream every"
)


def send(message):
    print("D48", next(numbers), time.time_ns() // 1000, message, flush=True)


def forward(path, line):
    if path == events:
        if re.fullmatch(r"(INIT|T|R)( -?\d+)+", line):
            send(line)
    elif match := native.search(line):
        text = line[match.start():][:360]
        if text.startswith("FileExpertSource: allocating"):
            (events.parent / "subscribe").touch()
        if not any(s in text for s in ("/srv/", "/root/", "/opt/", "/tmp/", "http:", "https:", "key=")):
            send("L " + text)


send("TAP " + str(os.getpid()))
while True:
    for path in [events, *root.glob("*/engine.log")]:
        try:
            with path.open("rb") as f:
                if path.stat().st_size >= offsets.get(path, 0):
                    f.seek(offsets.get(path, 0))
                while True:
                    line = f.readline()
                    if not line.endswith(b"\n"):
                        break
                    offsets[path] = f.tell()
                    forward(path, line.decode(errors="replace").strip())
        except FileNotFoundError:
            continue
    time.sleep(0.05)
