"""Build the standalone load test ZIP from the original 15-window Chat kit. See README.md."""
import argparse
import hashlib
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from soak_chat import load_windows


INPUT_SHA256 = "13e56140e96bc4282acd4ecba973edadefea4a6612328ac630458733e11c234d"


def build(kit, dest):
    src = Path(__file__).resolve().parent
    windows = load_windows(kit / "input")
    digest = hashlib.sha256()
    for _, raw, _ in windows:
        digest.update(raw)
    if digest.hexdigest() != INPUT_SHA256:
        raise ValueError("Expected the original 15-window Chat dataset")

    manifest = json.loads((kit / "manifest.json").read_bytes())
    sources = [dict(window=w["index"] + 1, vendor=w["vendor"], source=w["source"],
                    start_s=w["offset_s"] + w["start_s"], end_s=w["offset_s"] + w["end_s"])
               for w in manifest]
    if [w["window"] for w in sources] != [number for number, _, _ in windows]:
        raise ValueError("Source windows differ from the input files")

    # Only ship the runner, public attribution and the pinned payloads.
    files = {
        "README.md": (src / "LAN-12H.md").read_bytes(),
        "soak_chat.py": (src / "soak_chat.py").read_bytes(),
        "soak_report.py": (src / "soak_report.py").read_bytes(),
        "sources.json": json.dumps(sources, ensure_ascii=False, indent=2).encode(),
    }
    for name in ("LICENSE", "wh.md", "vox.md"):
        files[name] = (kit / name).read_bytes()
    for number, raw, _ in windows:
        files[f"input/{number - 1}.json"] = raw
    files["SHA256SUMS"] = "".join(
        f"{hashlib.sha256(data).hexdigest()}  {name}\n" for name, data in files.items()
    ).encode()

    with ZipFile(dest, "x", compression=ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(f"qwen4-chat/{name}", data)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kit", type=Path, help="Original private Chat kit directory")
    parser.add_argument("dest", type=Path, help="New ZIP file outside version control")
    args = parser.parse_args()
    build(args.kit, args.dest)
