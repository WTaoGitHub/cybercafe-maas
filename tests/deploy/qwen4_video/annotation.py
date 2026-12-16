"""Shared structural checks for first-person video annotations."""
import json

from jsonschema import Draft202012Validator


def check_annotation(schema, text):
    try:
        result = json.loads(text)
    except ValueError:
        return dict(schema_ok=False, segments=0, ordered=False, bilingual=False, evidence_present=False)
    valid = Draft202012Validator(schema).is_valid(result)
    if not valid:
        return dict(schema_ok=False, segments=0, ordered=False, bilingual=False, evidence_present=False)
    segments = result["segments"]
    ids = [s["start_image"] for s in segments]
    first = schema["properties"]["segments"]["prefixItems"][0]["properties"]["start_image"]["enum"][0]
    bilingual = all(s[k].strip() for s in segments for k in
                    ("title_zh", "title_en", "description_zh", "description_en"))
    return dict(schema_ok=True, segments=len(ids), ordered=ids[0] == first and ids == sorted(set(ids)),
                bilingual=bilingual, evidence_present=all(s["evidence"] for s in segments))
