"""Offline checks for public Responses replay."""
import json
from unittest.mock import MagicMock

import pytest

import replay_public as public


def test_public_request_and_mapped_response(monkeypatch):
    client = MagicMock()
    response = client.post.return_value.__enter__.return_value
    response.status_code = 200
    body = {"model": "original", "input": [{"content": [{}, {}]}], "text": {"format": {"schema": {}}}}
    final = dict(model=public.MAPPED, status="completed", usage={"input_tokens": 123})
    response.iter_lines.return_value = [
        b'data: {"type":"response.output_text.delta","delta":"ok"}',
        b"data: " + json.dumps(dict(type="response.completed", response=final)).encode(),
    ]
    checks = dict(schema_ok=True, ordered=True, bilingual=True, evidence_present=False)
    validate = MagicMock(return_value=checks)
    monkeypatch.setattr(public, "validate", validate)
    args = client, "https://example.org/v1/responses", json.dumps(body), "test-1"
    row = public.measure(*args)
    validate.assert_called_once_with(dict(body, model=public.MODEL), "ok")
    assert row["structure_ok"] is False and row["usage"] == final["usage"]
    sent = client.post.call_args.kwargs
    assert json.loads(sent["data"]) == dict(body, model=public.MODEL)
    assert not sent["allow_redirects"] and sent["headers"]["X-Request-ID"] == "test-1"
    final["model"] = "other"
    response.iter_lines.return_value[-1] = b"data: " + json.dumps(dict(type="response.completed", response=final)).encode()
    with pytest.raises(RuntimeError, match="Unexpected response model"):
        public.measure(*args)
    response.iter_lines.return_value.pop()
    with pytest.raises(RuntimeError, match="Incomplete"):
        public.measure(*args)
