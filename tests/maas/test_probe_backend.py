"""Loopback checks for the disposable CPU backend."""
import http.client
import json
from pathlib import Path
import socket
import subprocess
import sys
import time


def test_probe_backend():
    script = Path(__file__).resolve().parents[2] / "scripts/maas/p0/probe_backend.py"
    for flags in ([], ["--identify"], ["--identify", "--ocr"]):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        proc = subprocess.Popen([sys.executable, str(script), "--port", str(port), *flags])
        try:
            client = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            for _ in range(60):
                try:
                    client.connect()
                    break
                except ConnectionRefusedError:
                    time.sleep(0.05)

            def post(**body):
                client.request("POST", "/v1/chat/completions", json.dumps(body))
                response = client.getresponse()
                return response.status, response.read()

            expected = f"{socket.gethostname()}:{port}" if flags else "P0 synthetic fixture"
            data = json.loads(post()[1])
            result = data["choices"][0]["message"]["content"]
            if "--ocr" in flags:
                assert json.loads(result) == dict(text="synthetic OCR", lines=[], elapsed_ms=0, node=expected)
            else:
                assert result == expected
            assert data["usage"]["total_tokens"] == (2 if flags else 0)
            assert expected.encode() in post(stream=True)[1]
            assert post(probe_fail="always_503")[0] == 503
            client.request("POST", "/native/echo", [b'{"hello":', b'"world"}'], encode_chunked=True)
            assert json.loads(client.getresponse().read())["payload"] == {"hello": "world"}
            client.request("POST", "/native/echo", b"100001\r\n", {"Transfer-Encoding": "chunked"})
            assert client.getresponse().status == 413
            if flags:
                for value in (-1, 30001, False, "500"):
                    assert post(probe_delay_ms=value)[0] == 400
                start = time.monotonic()
                assert post(probe_delay_ms=120)[0] == 200
                assert time.monotonic() - start >= 0.11
        finally:
            proc.terminate()
            proc.wait(timeout=5)


if __name__ == "__main__":
    test_probe_backend()
