"""Make synchronized frame pairs from two 24 fps washer renders.

Requires Python 3, Pillow >= 10.1 and FFmpeg on PATH (or set FFMPEG).
Run: python3 washer_compare.py old.mp4 new.mp4 comparison.jpg
"""
import io
import os
import subprocess
import sys

from PIL import Image, ImageDraw, ImageFont

FRAMES = (0, 96, 168, 240, 288, 312, 336, 359)


def sample(path):
    selection = "+".join(f"eq(n\\,{n})" for n in FRAMES)
    data = subprocess.check_output([
        os.environ.get("FFMPEG", "ffmpeg"), "-v", "error", "-i", path,
        "-vf", f"select={selection},scale=516:288,tile=1x{len(FRAMES)}",
        "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-",
    ])
    return Image.open(io.BytesIO(data))


def main(old, new, output):
    sheet = Image.new("RGB", (1120, 48 + 288 * len(FRAMES)), "#121821")
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default(size=18)
    for x, path, title in [(80, old, "Pika  /  v0.5.18"), (600, new, "Pika  /  v0.5.26")]:
        sheet.paste(sample(path), (x, 48))
        draw.text((x, 12), title, font=font, fill="white")
    for row, n in enumerate(FRAMES):
        draw.text((6, 180 + 288 * row), f"{n/24:.2f}s", font=font, fill="white")
    sheet.save(output, quality=94)


if __name__ == "__main__":
    main(*sys.argv[1:])
