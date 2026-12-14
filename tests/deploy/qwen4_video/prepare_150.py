"""Prepare 150 serial Responses requests from two pinned first-person datasets."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import runpy
import subprocess


# Sample counts at 4 fps, with a mix of short final windows.
COUNTS = (152, 184, 156, 180, 160, 176, 164, 172, 166, 170, 154, 182, 158, 178, 162, 174, 168,
          200, 203, 206, 209, 212)
FACTORY = ((1, 3), (3, 17), (4, 24), (6, 38), (7, 45), (8, 1),
           (1, 8), (2, 15), (3, 22), (4, 29), (5, 36), (6, 43))


def plan(source):
    files = {}
    for vendor in ("wh", "vox"):
        inventory = json.loads((source / (vendor + ".json")).read_bytes())["siblings"]
        files[vendor] = {e["rfilename"]: e["lfs"]["sha256"] for e in inventory
                         if e["rfilename"].endswith(".mp4")}
    home = sorted(files["wh"])[:19]
    for i, count in enumerate(COUNTS):
        if i < len(home):
            yield "wh", home[i], files["wh"][home[i]], 120, 0, 0
        worker, video = FACTORY[i % len(FACTORY)]
        offset = 90 * (i // len(FACTORY))
        name = f"data/factory051_worker{worker:03d}_{video:05d}.mp4"
        # One crop retains six trailing context frames beyond the annotation range.
        yield "vox", name, files["vox"][name], count, 6 if i == 0 else 0, offset


def extract(src, dest, count, offset, ffmpeg):
    dest.mkdir()
    proc = subprocess.Popen([ffmpeg, "-nostdin", "-v", "error", "-threads", "3", "-ss", str(offset), "-i", str(src),
                             "-an", "-vf", "fps=4,scale=768:432,pad=768:504:0:36,setsar=1",
                             "-frames:v", str(count), "-q:v", "3", str(dest / "%04d.jpg")])
    print(src.name, "ffmpeg", proc.pid, flush=True)
    if proc.wait() or len(list(dest.glob("*.jpg"))) != count:
        raise RuntimeError("Frame extraction failed: " + src.name)


def windows(folder, n, extra):
    frames = []
    data = {}
    for k in range(n + extra):
        path = folder / f"{k+1:04d}.jpg"
        jpeg = path.read_bytes()
        digest = hashlib.sha256(jpeg).hexdigest()
        data[digest] = jpeg
        frames.append(dict(id=f"IMG_{15*k:06d}", file=path.name, sha256=digest))
    for start in range(0, n, 48):
        end = min(start+48, n)
        images = []
        for k in range(max(0, start-6), min(n+extra, end+6)):
            role = "context_before" if k < start else "target" if k < end else "context_after"
            images.append(dict(frames[k], role=role))
        yield dict(start_s=start/4, end_s=end/4, images=images), data


def main():
    p = argparse.ArgumentParser()
    p.add_argument("kit", type=Path, help="Trusted repro kit containing request.py and template.json")
    p.add_argument("source", type=Path)
    p.add_argument("dest", type=Path, help="New private working directory")
    p.add_argument("--ffmpeg", default="ffmpeg")
    args = p.parse_args()
    create = runpy.run_path(str(args.kit / "request.py"))["create_request"]
    template = json.loads((args.kit / "template.json").read_bytes())
    args.dest.mkdir(mode=0o700)
    (args.dest / "input").mkdir()
    manifest, clips, targets, totals = [], set(), set(), Counter()
    for clip, (vendor, name, sha, n, extra, offset) in enumerate(plan(args.source)):
        src = args.source / Path(name).name
        if (sha, offset) in clips or hashlib.sha256(src.read_bytes()).hexdigest() != sha:
            raise ValueError("Duplicate clip or checksum mismatch: " + name)
        clips.add((sha, offset))
        folder = args.dest / str(clip)
        extract(src, folder, n+extra, offset, args.ffmpeg)
        for meta, data in windows(folder, n, extra):
            seq = tuple(f["sha256"] for f in meta["images"] if f["role"] == "target")
            if seq in targets:
                raise ValueError("Duplicate target window: " + name)
            targets.add(seq)
            totals.update(f["role"] for f in meta["images"])
            body = create(template, meta, data.__getitem__)
            body.update(model="qwen4-35b-a3b-ud-q4-k-xl", stream=True, store=False)
            payload = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
            index = len(manifest)
            (args.dest / "input" / f"{index}.json").write_bytes(payload)
            manifest.append(dict(meta, index=index, clip=clip, vendor=vendor, source=name, offset_s=offset,
                                 request_sha256=hashlib.sha256(payload).hexdigest()))
    if (len(clips) != 41 or len(targets) != 150 or
            totals != dict(target=6166, context_before=654, context_after=660)):
        raise ValueError("Unexpected window distribution")
    (args.dest / "manifest.json").write_text(json.dumps(manifest))
    print(len(clips), len(targets), totals)


if __name__ == "__main__":
    main()
