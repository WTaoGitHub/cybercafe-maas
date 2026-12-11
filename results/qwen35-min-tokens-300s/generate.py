"""Reconstruct the 2026-12-11 EvalScope random workload locally."""
import argparse
import hashlib
import json
from itertools import chain
from pathlib import Path
from threading import Event

from evalscope.perf.arguments import Arguments
from evalscope.perf.plugin.api.openai_api import OpenaiPlugin
from evalscope.perf.plugin.datasets.random_dataset import RandomDatasetPlugin
from evalscope.utils.model_utils import seed_everything


def generate(phase, tokenizer):
    count, seed = {"warm": (15, 2026121137), "formal": (1200, 2026121127)}[phase]
    seed_everything(seed)
    args = Arguments(
        model="qwen3.5-9b-fp8", dataset="random", tokenizer_path=str(tokenizer),
        apply_chat_template=True, min_prompt_length=1300, max_prompt_length=1500,
        prefix_length=0, num_workers=1, number=count, parallel=15, seed=seed,
        stream=True, temperature=0, max_tokens=[180, 256], min_tokens=180,
        extra_args={"chat_template_kwargs": {"enable_thinking": False}},
    )
    # Arguments normalizes CLI sweeps to lists. The benchmark resolves each run to scalars.
    args.number, args.parallel = count, 15
    api = OpenaiPlugin(args)
    dataset = RandomDatasetPlugin(args)
    candidates = chain(dataset.build_messages(), dataset.replacement_messages(count, Event()))
    accepted = []
    seen = set()
    lengths = []
    for number, messages in enumerate(candidates, 1):
        template = dataset.tokenizer.apply_chat_template(
            messages, tokenize=False, add_generation_prompt=True, enable_thinking=False,
        )
        length = len(dataset.tokenizer.encode(template, add_special_tokens=False))
        fingerprint = hashlib.sha256(json.dumps(messages,sort_keys=True).encode()).hexdigest()
        if 1300 <= length <= 1500 and fingerprint not in seen:
            seen.add(fingerprint)
            lengths.append(length)
            accepted.append(messages)
            if len(accepted) == count:
                break
        if number >= 20 * count:
            raise ValueError("Too few candidates meet the input length bounds.")
    if len(accepted) != count:
        raise ValueError("Incomplete candidate stream.")

    # The benchmark constructs the request bodies after collecting the dataset.
    lines = []
    for messages in accepted:
        request = api.build_request(messages)
        request.pop("seed", None)
        lines.append(json.dumps(request, ensure_ascii=True, separators=(",", ":")) + "\n")
    return "".join(lines).encode(), number, lengths


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=["warm", "formal"])
    parser.add_argument("tokenizer", type=Path)
    parser.add_argument("--output", type=Path, help="Write JSONL to a new file.")
    args = parser.parse_args()
    data, candidates, lengths = generate(args.phase, args.tokenizer)
    digest = hashlib.sha256(data).hexdigest()
    print(f"{args.phase}: candidates={candidates}, sha256={digest}")
    if args.output:
        with args.output.open("xb") as output:
            output.write(data)
        args.output.with_suffix(".lengths.json").write_text(json.dumps(lengths))


if __name__ == "__main__":
    main()
