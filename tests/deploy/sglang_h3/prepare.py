"""Stage only FL2VA configs, VAEs and the two ConvRot W4A8 files for GPUStack tests."""

import argparse
import hashlib
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

OFFICIAL = "MiniMaxAI/MiniMax-H3"
QUANT = "Winnougan/MiniMax-H3-INT4_Convrot_ComfyUI"
REVISIONS = {
    OFFICIAL: "42ed227ee7df40d41602854ae760620d6eb651fe",
    QUANT: "6387f8cd370fd8b4deaa9aa7e9e1be4d7298e7df",
}
DIT = "minimax_h3_fl2va_pruned-w4a8_convrot_pruned.safetensors"
ENCODER = "qwen3vl_32b_minimax_h3-w4a8_convrot.safetensors"
SHA256 = {
    DIT: "8b624de0ab7554bb507c4486093d4c93e0bf2eb2a40c2382f26eb0af7cd97407",
    ENCODER: "808e3b351e71e3dd2444e2cdd6accc701e5b40254ede13d481936e6332c7a0e2",
    "FL2VA/video_vae/source/model.safetensors":
        "5f0c2e161d895a9fee7645ca32d4a7e3a22b90cacfcbeba62ec999cdbbefe0d3",
    "FL2VA/audio_vae/model.safetensors":
        "37dddc2f3e6d5d5139d823d5ea283bbf304dadcb885b1ccda818aa13dade5ea2",
}


def files():
    yield from SHA256
    for name in (
        "model_index.json", "audio_vae/config.json", "audio_vae/config.yaml",
        "audio_vae/metadata.json", "video_vae/config.json",
        "video_vae/source/config.json", "text_encoder/config.json",
        "transformer/config.json",
    ):
        yield "FL2VA/" + name
    for folder in ("tokenizer", "text_encoder", "processor"):
        names = ["tokenizer.json", "tokenizer_config.json", "vocab.json", "merges.txt"]
        if folder != "tokenizer":
            names += ["chat_template.json", "preprocessor_config.json",
                      "video_preprocessor_config.json"]
        for name in names:
            yield f"FL2VA/{folder}/{name}"


def stage(root, name):
    from huggingface_hub import hf_hub_download

    repo = QUANT if name in (DIT, ENCODER) else OFFICIAL
    for retry in range(6):
        try:
            source = Path(hf_hub_download(repo, name, revision=REVISIONS[repo]))
            break
        except Exception:
            if retry == 5:
                raise
            time.sleep(6 * (retry + 1))
    if name in SHA256:
        with source.open("rb") as stream:
            actual = hashlib.file_digest(stream, "sha256").hexdigest()
        if actual != SHA256[name]:
            raise ValueError(f"{name} checksum mismatch")
        print("verified", name, actual, flush=True)
    target = root / name
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_symlink() and target.resolve() == source.resolve():
        return
    target.symlink_to(source.absolute())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, nargs="?", help="Omit to list files offline")
    args = parser.parse_args()
    if args.directory is None:
        print(*files(), sep="\n")
        return
    with ThreadPoolExecutor(6) as pool:
        list(pool.map(lambda name: stage(args.directory, name), files()))


if __name__ == "__main__":
    main()
