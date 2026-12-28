"""Offline reproduction of the 2,048-token Lite-EDL Chat comparison for #165.

Use Python 3.10+ and jsonschema>=4.18. Run from this directory, with private
input and output paths outside the repository. Rows start at 1.
  python3 evalscope_nonstream.py evalscope.jsonl 1 > request.json
  python3 evalscope_nonstream.py evalscope.jsonl 1 public.json private.json

Add --no-format to both commands to omit only response_format. The original
per-row schema stays local. For this comparison, report both the raw result
and a separate field check inside a single complete Markdown code block.

Send the exact same request bytes once per authorized Chat endpoint. Supply
HTTP 200 bodies without headers. Never archive images, prompts or responses.
This tool sends no traffic and never repairs truncated JSON. Missing field
counts are per segment, not per window.
If the root is an array of segment objects, retain the root type failure
and count missing fields separately without rewriting the response.
"""
import argparse
import json
import re
import sys
from pathlib import Path

from jsonschema import Draft202012Validator

from annotation import check_annotation


MODEL = "Qwen4-35B-A3B-Lite-EDL"


def request_bytes(line, *, no_format=False):
    body = json.loads(line)
    if "model" in body or body.get("stream") is not True or body.get("max_tokens") != 8192:
        raise ValueError("Expected the original 8,192-token streaming Chat sample without model")
    Draft202012Validator.check_schema(body["response_format"]["json_schema"]["schema"])
    body.pop("stream_options", None)
    body.update(model=MODEL, stream=False, max_tokens=2048)
    if no_format:
        del body["response_format"]
    return json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()


def inspect_reply(schema, response, *, check_fenced=False):
    choice, = response["choices"]
    text = choice["message"]["content"]
    usage = response["usage"]
    result = dict(model_ok=response["model"] == MODEL, finish=choice["finish_reason"],
                  i=usage["prompt_tokens"], o=usage["completion_tokens"], fence="```" in text)
    result.update(inspect_text(schema, text))
    if check_fenced and not result["parsed"]:
        match = re.fullmatch(r"\s*```(?:json)?[ \t]*\r?\n(.*?)\r?\n[ \t]*```\s*", text, re.I | re.S)
        if match:
            result["inside_fence"] = inspect_text(schema, match[1])
    return result


def inspect_text(schema, text):
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        return dict(parsed=False)
    errors = list(Draft202012Validator(schema).iter_errors(value))
    result = dict(parsed=True, schema_ok=not errors, errors=[e.validator for e in errors[:16]])
    if isinstance(value, list):
        result["root_array"] = True
        segments = value
    else:
        segments = value.get("segments") if isinstance(value, dict) else None
    if isinstance(segments, list) and segments and all(isinstance(s, dict) for s in segments):
        result["segments"] = len(segments)
        result["missing_en"] = sum("description_en" not in s for s in segments)
        result["nonstring_en"] = sum("description_en" in s and not isinstance(s["description_en"], str)
                                     for s in segments)
        result["empty_en"] = sum(isinstance(s.get("description_en"), str)
                                 and not s["description_en"].strip() for s in segments)
        result["missing_evidence"] = sum("evidence" not in s for s in segments)
        if not isinstance(value, list):
            result["evidence_errors"] = sum("evidence" in e.absolute_path for e in errors)
    if not errors:
        result.update(check_annotation(schema, text))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("row", type=int)
    parser.add_argument("replies", type=Path, nargs="*")
    parser.add_argument("--no-format", action="store_true")
    args = parser.parse_args()
    with args.dataset.open("rb") as rows:
        record = next((line for i, line in enumerate(rows, 1) if i == args.row), None)
    if record is None:
        parser.error("Row outside the dataset")
    payload = request_bytes(record, no_format=args.no_format)
    if not args.replies:
        sys.stdout.buffer.write(payload)
    schema = json.loads(record)["response_format"]["json_schema"]["schema"]
    for path in args.replies:
        checks = inspect_reply(schema, json.loads(path.read_bytes()), check_fenced=args.no_format)
        print(path.name, json.dumps(checks))
