"""Build five time-aligned 60-image Responses payloads using a reviewed local repro kit."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

CLIPS = ("folding-clothes", "arranging-fruit", "cleaning-stove", "dishwashing-5", "cooking-tteokgalbi")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("kit", type=Path, help="Trusted Qwen4-4070Ti-repro with request.py")
    p.add_argument("source", type=Path, help="60BASE sample videos, metadata.jsonl and LICENSE")
    p.add_argument("dest", type=Path)
    p.add_argument("--ffmpeg", default="ffmpeg")
    args = p.parse_args()
    metadata = {m["file_name"]: m for m in map(json.loads, (args.source / "metadata.jsonl").read_text().splitlines())}
    manifest = json.loads((args.kit / "frames.json").read_text())["images"]
    roles = ["context_before"]*6 + ["target"]*48 + ["context_after"]*6
    if [f["role"] for f in manifest] != roles or [f["file"] for f in manifest] != [f"{n:03d}.jpg" for n in range(1,61)]:
        p.error("Expected example frames 001..060 with 6/48/6 roles")
    args.dest.mkdir(exist_ok=False)
    shutil.copyfile(args.source / "LICENSE", args.dest / "LICENSE")
    for i, clip in enumerate(CLIPS):
        src = args.source / (clip + ".mp4")
        if hashlib.sha256(src.read_bytes()).hexdigest() != metadata[src.name]["sha256"]:
            raise ValueError("Checksum mismatch: " + clip)
        work = args.dest / clip
        work.mkdir()
        shutil.copyfile(args.kit / "frames.json", work / "frames.json")
        # Keep the example IDs as logical identifiers. 60 samples start 2.5 s into the clip.
        proc = subprocess.Popen([args.ffmpeg, "-nostdin", "-v", "error", "-ss", "2.5", "-i", str(src),
                                 "-an", "-vf", "fps=4,scale=768:432,pad=768:504:0:36,setsar=1",
                                 "-frames:v", "60", "-q:v", "3", str(work / "%03d.jpg")])
        print(clip, "ffmpeg", proc.pid, flush=True)
        if proc.wait():
            raise RuntimeError("Frame extraction failed")
        raw = subprocess.check_output([sys.executable, "-B", str(args.kit / "request.py"), str(work)])
        body = json.loads(raw)
        content = body["input"][0]["content"]
        if (content[0]["text"] != (args.kit / "prompt-60.txt").read_text().rstrip()
                or len(content) != 61 or not all(item["type"] == "input_image" for item in content[1:])):
            raise ValueError("Prompt or image count differs from the reference")
        body["model"] = "qwen4-35b-a3b-ud-q4-k-xl"
        payload = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
        (args.dest / f"{i}.json").write_bytes(payload)
        print(i, len(payload), hashlib.sha256(payload).hexdigest(), flush=True)


if __name__ == "__main__":
    main()
