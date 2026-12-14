"""Build time-aligned 60-image Responses payloads using a reviewed local repro kit."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

CLIPS = ("folding-clothes", "arranging-fruit", "cleaning-stove", "dishwashing-5", "cooking-tteokgalbi")
STABILITY_PAIRS = (
    ("folding-clothes", "ego_pick_place_01"),
    ("cleaning-refrigerator", "ego_organizing_bathroom_01"),
    ("dishwashing-2", "ego_tidying_bedroom_01"),
    ("vacuuming", "ego_reorient_place_01"),
    ("cutting-vegetables", "ego_washing_dishes_01"),
    ("cooking-tteokgalbi", "ego_bimanual_place_01"),
    ("dishwashing-4", "ego_tidying_bedroom_03"),
    ("folding-towels", "ego_washing_dishes_02"),
    ("cleaning-fish-tank", "ego_pick_place_03"),
    ("arranging-fruit", "ego_bimanual_place_02"),
    ("dishwashing-5", "ego_reorient_place_02"),
    ("cleaning-stove", "ego_organizing_bathroom_02"),
    ("folding-clothes-2", "ego_washing_dishes_03"),
    ("cutting-apple", "ego_tidying_bedroom_04"),
    ("dishwashing-7", "ego_pick_place_04"),
)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("kit", type=Path, help="Trusted Qwen4-4070Ti-repro with request.py")
    p.add_argument("source", type=Path, help="60BASE sample videos, metadata.jsonl and LICENSE")
    p.add_argument("dest", type=Path)
    p.add_argument("--ffmpeg", default="ffmpeg")
    p.add_argument("--stability", action="store_true", help="Interleave 15 60BASE and 15 WhissleAI clips")
    args = p.parse_args()
    metadata = {m["file_name"]: m for m in map(json.loads, (args.source / "metadata.jsonl").read_text().splitlines())}
    manifest = json.loads((args.kit / "frames.json").read_text())["images"]
    roles = ["context_before"]*6 + ["target"]*48 + ["context_after"]*6
    if [f["role"] for f in manifest] != roles or [f["file"] for f in manifest] != [f"{n:03d}.jpg" for n in range(1,61)]:
        p.error("Expected example frames 001..060 with 6/48/6 roles")
    args.dest.mkdir(exist_ok=False)
    shutil.copyfile(args.source / "LICENSE", args.dest / "LICENSE")
    clips = CLIPS
    if args.stability:
        wh = json.loads((args.source / "wh.json").read_text())
        for entry in wh["siblings"]:
            if entry["rfilename"].endswith(".mp4"):
                metadata[Path(entry["rfilename"]).name] = entry["lfs"]
        shutil.copyfile(args.source / "WH-README.md", args.dest / "WH-README.md")
        clips = tuple(name for pair in STABILITY_PAIRS for name in pair)
    seen = set()
    for i, clip in enumerate(clips):
        src = args.source / (clip + ".mp4")
        digest = hashlib.sha256(src.read_bytes()).hexdigest()
        if digest in seen:
            raise ValueError("Duplicate video: " + clip)
        seen.add(digest)
        if digest != metadata[src.name]["sha256"]:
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
