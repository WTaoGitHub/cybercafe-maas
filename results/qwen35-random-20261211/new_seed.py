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


EXPECTED_SHA256 = {
    "warm": "e34e2e510eb332a43e7e1f263db8e40ee409e97020a625279bad1b5b2e2ba8c8",
    "formal": "308377d413b8e91b342e3644a91937248dfe0295937b55fd66e4af897cbea4e3",
}


def generate(phase, tokenizer):
    count, seed = {"warm": (15, 2026121189), "formal": (150, 2026121115)}[phase]
    seed_everything(seed)
    args = Arguments(
        model="qwen3.5-9b-fp8", dataset="random", tokenizer_path=str(tokenizer),
        apply_chat_template=True, min_prompt_length=1300, max_prompt_length=1500,
        prefix_length=0, num_workers=1, number=count, parallel=15, seed=seed,
        stream=True, temperature=0, max_tokens=[180, 256],
        extra_args={"chat_template_kwargs": {"enable_thinking": False}},
    )
    # Arguments normalizes CLI sweeps to lists. The benchmark resolves each run to scalars.
    args.number, args.parallel = count, 15
    api = OpenaiPlugin(args)
    dataset = RandomDatasetPlugin(args)
    candidates = chain(dataset.build_messages(), dataset.replacement_messages(count, Event()))
    accepted = []
    for number, messages in enumerate(candidates, 1):
        template = dataset.tokenizer.apply_chat_template(
            messages, tokenize=False, add_generation_prompt=True, enable_thinking=False,
        )
        length = len(dataset.tokenizer.encode(template, add_special_tokens=False))
        if 1300 <= length <= 1500:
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
    return "".join(lines).encode(), number


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=["warm", "formal"])
    parser.add_argument("tokenizer", type=Path)
    parser.add_argument("--output", type=Path, help="Write JSONL to a new file.")
    args = parser.parse_args()
    data, candidates = generate(args.phase, args.tokenizer)
    digest = hashlib.sha256(data).hexdigest()
    if digest != EXPECTED_SHA256[args.phase]:
        raise ValueError(f"Request SHA-256 differs from the benchmark archive: {digest}")
    print(f"{args.phase}: candidates={candidates}, sha256={digest}")
    if args.output:
        with args.output.open("xb") as output:
            output.write(data)


if __name__ == "__main__":
    main()
