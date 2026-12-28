"""Offline reproduction of the 2,048-token Lite-EDL Chat comparison for #165.

Use Python 3.10+ and jsonschema>=4.18. Run from this directory, with private
input and output paths outside the repository. Rows start at 1.
  python3 evalscope_nonstream.py evalscope.jsonl 1 > request.json
  python3 evalscope_nonstream.py evalscope.jsonl 1 public.json private.json

Send the exact same request bytes once per authorized Chat endpoint. Supply
HTTP 200 bodies without headers. Never archive images, prompts or responses.
This tool sends no traffic. It checks raw content without stripping fences or
repairing truncated JSON. Missing field counts are per segment, not per window.
"""
import argparse
import json
import sys
from pathlib import Path

from jsonschema import Draft202012Validator

from annotation import check_annotation


MODEL = "Qwen4-35B-A3B-Lite-EDL"


def request_bytes(line):
    body = json.loads(line)
    if "model" in body or body.get("stream") is not True or body.get("max_tokens") != 8192:
        raise ValueError("Expected the original 8,192-token streaming Chat sample without model")
    Draft202012Validator.check_schema(body["response_format"]["json_schema"]["schema"])
    body.pop("stream_options", None)
    body.update(model=MODEL, stream=False, max_tokens=2048)
    return json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()


def inspect_reply(schema, response):
    choice, = response["choices"]
    text = choice["message"]["content"]
    usage = response["usage"]
    result = dict(model_ok=response["model"] == MODEL, finish=choice["finish_reason"],
                  i=usage["prompt_tokens"], o=usage["completion_tokens"], fence="```" in text)
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        return dict(result, parsed=False)
    errors = list(Draft202012Validator(schema).iter_errors(value))
    result.update(parsed=True, schema_ok=not errors, errors=[e.validator for e in errors[:16]])
    segments = value.get("segments") if isinstance(value, dict) else None
    if isinstance(segments, list) and all(isinstance(s, dict) for s in segments):
        result["missing_en"] = sum("description_en" not in s for s in segments)
        result["empty_en"] = sum(isinstance(s.get("description_en"), str)
                                 and not s["description_en"].strip() for s in segments)
        result["missing_evidence"] = sum("evidence" not in s for s in segments)
        result["evidence_errors"] = sum("evidence" in e.absolute_path for e in errors)
    if not errors:
        result.update(check_annotation(schema, text))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("row", type=int)
    parser.add_argument("replies", type=Path, nargs="*")
    args = parser.parse_args()
    with args.dataset.open("rb") as rows:
        record = next((line for i, line in enumerate(rows, 1) if i == args.row), None)
    if record is None:
        parser.error("Row outside the dataset")
    payload = request_bytes(record)
    if not args.replies:
        sys.stdout.buffer.write(payload)
    schema = json.loads(payload)["response_format"]["json_schema"]["schema"]
    for path in args.replies:
        print(path.name, json.dumps(inspect_reply(schema, json.loads(path.read_bytes()))))
