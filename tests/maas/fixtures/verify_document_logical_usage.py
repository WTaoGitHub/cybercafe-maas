r"""Verify logical token usage for the 18 Unlimited-OCR-2 GPUStack requests.

Generate a matrix with make_document_token_probe.py and score its original
request JSON files with count_unlimited_ocr_input.py before passing them here.

Run from the repository root with the MaaS test environment, GPUSTACK_BASE_URL
for the authorized GPUStack logical gateway, and a scoped GPUSTACK_API_KEY:

    python -B tests/maas/fixtures/verify_document_logical_usage.py \
        --manifest <matrix>/manifest.json --reference <reference.jsonl> \
        --model <candidate-logical-model> <new-output-directory>

Use --document-tokens for the unified usage field. Its input must equal the
offline reference and its output must match native completion usage and the
completed-window counts when the engine emits split metadata.

Only the top-level request model is changed. Original request and offline
reference hashes are checked before inference. Requests are sent serially,
with one attempt each and two intentional identical requests from the matrix.
A failing response ends the run. Raw replies and transport state remain in
the private output directory. summary.jsonl contains no credential or URL.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests/maas/fixtures"))

from maas_platform.document_output import PAGES_PER_WINDOW, parse_document_output
from maas_platform.errors import ServiceError
from run_gateway_document_probe import submit

EXPECTED_MARKER = re.compile(r"\bRECORD\s+(?:ALPHA|BRAVO|CHARLIE|DELTA|ECHO)\b", re.I)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def prepare(model, manifest_path, reference_path, output):
    matrix = manifest_path.parent
    manifest = json.loads(manifest_path.read_bytes())
    refs = {row["payload"]: row for row in map(json.loads, reference_path.read_text().splitlines())}
    requests = output / "requests"
    requests.mkdir(mode=0o700)
    inputs = {}
    for case in manifest["cases"]:
        identity = case["case"]
        name = case["request"]
        if not re.fullmatch(r"[a-z0-9-]+", identity) or name != f"{identity}.json" or identity in inputs:
            raise ValueError("invalid or duplicate matrix case")
        raw = (matrix / name).read_bytes()
        ref = refs[name]
        if not digest(raw) == case["request_sha256"] == ref["request_sha256"]:
            raise ValueError(f"source digest mismatch for {name}")
        marker = b'{"model": ' + json.dumps(manifest["model"]).encode()
        if not raw.startswith(marker + b','):
            raise ValueError(f"source model prefix mismatch for {name}")
        replaced = b'{"model": ' + json.dumps(model).encode() + raw[len(marker):]
        request = requests / name
        request.write_bytes(replaced)
        inputs[identity] = (case, ref, request, digest(replaced))
    repeats = manifest["repeat_requests"]
    if len(inputs) != 16 or len(refs) != 16 or repeats != ["scale-04-150", "mix-a3-after-200"]:
        raise ValueError("unexpected sample matrix")
    names = list(inputs)
    end = names.index("contrast-small-before-150")
    attempts = [(name, False) for name in names[:end]] + [(name, True) for name in repeats]
    attempts.extend((name, False) for name in names[end:])
    return inputs, attempts


def extract(row, response, case, *, document_tokens=False):
    usage = response.get("usage") or {}
    metadata = response.get("metadata") or {}
    choices = response.get("choices") or [{}]
    row.update(
        prompt_tokens=usage.get("prompt_tokens"),
        completion_tokens=usage.get("completion_tokens"),
        total_tokens=usage.get("total_tokens"),
        cached_tokens=(usage.get("prompt_tokens_details") or {}).get("cached_tokens"),
        reused_batches=metadata.get("doc_split_reused_batches"),
        finish_reason=choices[0].get("finish_reason"),
        actual_windows=metadata.get("doc_split_batches", 1),
    )
    result = parse_document_output({"envelope": response, "pages": case["pages"],
                                    "provenance": {}, "parameters": {"dpi": case["dpi"]}})
    row["page_markers"] = [
        [" ".join(match.upper().split()) for match in EXPECTED_MARKER.findall(page["markdown"])]
        for page in result["pages"]
    ]
    if row["page_markers"] != [[page["marker"]] for page in case["pages"]]:
        raise ValueError("page marker or order differs")
    numbers = row["prompt_tokens"], row["completion_tokens"], row["total_tokens"]
    if any(type(n) is not int or n < 0 for n in numbers) or numbers[0] + numbers[1] != numbers[2]:
        raise ValueError("original usage fields are inconsistent")
    if not document_tokens:
        row["logical_prompt_tokens"] = usage.get("logical_prompt_tokens")
        if (type(row["logical_prompt_tokens"]) is not int
                or row["logical_prompt_tokens"] != row["logical_reference"]):
            raise ValueError("logical token count differs")
        return

    counts = usage.get("document_tokens")
    if not isinstance(counts, dict) or set(counts) != {"input_tokens", "output_tokens"}:
        raise ValueError("document token pair is missing or invalid")
    row["document_tokens"] = counts
    if type(counts["input_tokens"]) is not int or counts["input_tokens"] != row["logical_reference"]:
        raise ValueError("document input token count differs")
    if type(counts["output_tokens"]) is not int or counts["output_tokens"] != row["completion_tokens"]:
        raise ValueError("document output token count differs from native completion usage")
    row["legacy_logical_prompt_tokens_present"] = "logical_prompt_tokens" in usage
    if row["legacy_logical_prompt_tokens_present"]:
        raise ValueError("retired logical_prompt_tokens field is still present")
    # Check engine diagnostics in this probe. The MaaS receipt consumes only the pair.
    if any(count > 2**63 - 1 for count in numbers[:2]):
        raise ValueError("original usage fields exceed the supported range")
    raw_metadata = response.get("metadata")
    if raw_metadata is not None and not isinstance(raw_metadata, dict):
        raise ValueError("document output token count lacks completed-window evidence")
    window_field = "doc_split_batch_completion_tokens"
    windows = metadata.get(window_field)
    if (result["window_count"] == 1 and "doc_split_batches" not in metadata
            and window_field not in metadata):
        row["output_evidence"] = "single_window"
        return
    if (type(windows) is not list or len(windows) != result["window_count"]
            or any(type(count) is not int or not 0 <= count <= 2**63 - 1 for count in windows)
            or sum(windows) != counts["output_tokens"]):
        raise ValueError("document output token count lacks completed-window evidence")
    row["output_evidence"] = "verified"
    row["window_output_tokens"] = windows


def run(model, manifest, reference, output, base, key, timeout, *, document_tokens=False):
    output.mkdir(mode=0o700)
    inputs, attempts = prepare(model, manifest, reference, output)
    originals = {}
    with (output / "summary.jsonl").open("x", encoding="utf-8") as summary:
        for name, repeat in attempts:
            case, ref, request, request_sha = inputs[name]
            label = name + ("-repeat" if repeat else "")
            reply_dir = output / label
            row = {
                "case": label,
                "dpi": case["dpi"],
                "pages": case["page_count"],
                "logical_reference": ref["logical_prompt_tokens"],
                "request_sha256": request_sha,
                "expected_windows": (case["page_count"] + PAGES_PER_WINDOW - 1) // PAGES_PER_WINDOW,
                "passed": False,
            }
            try:
                status = submit(request, reply_dir, base, key, timeout)
                state = json.loads((reply_dir / "state.json").read_bytes())
                for field in ("http_status", "client_posts", "elapsed_seconds", "response_sha256", "error_type"):
                    if field in state:
                        row[field] = state[field]
                if status != 0 or row.get("http_status") != 200 or row.get("client_posts") != 1:
                    raise ValueError("no completed HTTP 200 response")
                if state["request_sha256"] != request_sha:
                    raise ValueError("sent request digest differs")
                response = json.loads((reply_dir / "response.bin").read_bytes())
                extract(row, response, case, document_tokens=document_tokens)
                counts = row["document_tokens"] if document_tokens else {}
                repeated_input = counts["input_tokens"] if document_tokens else row["logical_prompt_tokens"]
                repeat_tuple = request_sha, repeated_input, row["actual_windows"]
                if repeat:
                    original_tuple, original_output = originals[name]
                    if original_tuple != repeat_tuple:
                        raise ValueError("repeated request body, input count, or windows differ")
                    if document_tokens:
                        row["repeat_output_matches"] = original_output == counts["output_tokens"]
                else:
                    originals[name] = repeat_tuple, counts.get("output_tokens")
                row["passed"] = True
            except (ValueError, KeyError, TypeError, AttributeError, OSError, ServiceError) as exc:
                row["failure"] = type(exc).__name__
                if type(exc) is ValueError:
                    row["failure_reason"] = str(exc)
            line = json.dumps(row, sort_keys=True, ensure_ascii=False)
            summary.write(line + "\n")
            summary.flush()
            print(line, flush=True)
            if not row["passed"]:
                return 1
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--timeout", type=float, default=180)
    parser.add_argument("--document-tokens", action="store_true")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if not args.model or not os.environ.get("GPUSTACK_BASE_URL") or not os.environ.get("GPUSTACK_API_KEY"):
        parser.error("expected --model, GPUSTACK_BASE_URL and GPUSTACK_API_KEY")
    os.umask(0o077)
    raise SystemExit(run(args.model, args.manifest, args.reference, args.output,
                         os.environ["GPUSTACK_BASE_URL"], os.environ["GPUSTACK_API_KEY"], args.timeout,
                         document_tokens=args.document_tokens))
