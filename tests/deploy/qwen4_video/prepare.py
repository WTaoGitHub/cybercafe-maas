"""Sample 7,480 non-overlapping frame positions in 150 clips for the Qwen4 GPUStack test."""
from pathlib import Path
import argparse
import random
import subprocess
import json


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("videos", type=Path)
    parser.add_argument("dest", type=Path)
    parser.add_argument("--ffmpeg", default="ffmpeg")
    args = parser.parse_args()
    args.dest.mkdir(parents=True, exist_ok=False)
    clips = []
    for video in sorted(args.videos.glob("*.mp4")):
        name = video.stem
        short = name.startswith("04-")
        extra = name.startswith("02-")
        count = 5 if short else 7 if extra else 6
        dest = args.dest / name
        dest.mkdir()
        vf = "crop=2160:1214:0:0," if name == "07-original" else ""
        vf += "fps=24,scale=864:480:force_original_aspect_ratio=decrease,pad=864:480:(ow-iw)/2:(oh-ih)/2"
        subprocess.run([args.ffmpeg, "-nostdin", "-v", "error", "-threads", "3", "-i", str(video),
                        "-an", "-vf", vf, "-threads", "2", "-q:v", "5", "-frames:v", str(50*count),
                        "-start_number", "0", str(dest / "%03d.jpg")], check=True)
        for i in range(count):
            frames = 49 if not short and i == 0 else 50
            for j in range(i*50, i*50 + frames):
                assert (dest / f"{j:03}.jpg").stat().st_size > 0
            clips.append(dict(video=name, start=i*50, frames=frames))
        print(name, count, flush=True)
    assert len(clips) == 150 and sum(c["frames"] for c in clips) == 7480
    random.Random(1214).shuffle(clips)
    (args.dest / "clips.json").write_text(json.dumps(clips, indent=2) + "\n")


if __name__ == "__main__":
    main()
