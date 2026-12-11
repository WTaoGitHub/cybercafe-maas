import json
import sys

import httpx
import pytest

import benchmark_public_chat as bench


@pytest.mark.parametrize(('floor', 'output', 'finish', 'error'), [
    (None, 179, 'stop', None), (0, 179, 'stop', None), (180, 180, 'stop', None),
    (180, 179, 'stop', 'usage_out_of_range'), (256, 256, 'length', 'incomplete'),
])
def test_probe_output_floor(monkeypatch, tmp_path, capsys, floor, output, finish, error):
    key_file = tmp_path / 'key'
    key_file.write_text('test_key')
    args = ['probe', '--url', 'https://maas.test/chat', '--model', 'qwen3.5-9b-fp8',
            '--key-file', str(key_file), '--run', 'probe']
    if floor is not None:
        args += ['--min-tokens', str(floor)]
    monkeypatch.setattr(sys, 'argv', ['bench', *args])
    real_client = httpx.Client

    def upstream(request):
        body = json.loads(request.content)
        assert ('min_tokens' in body) == (floor is not None)
        assert body.get('min_tokens') == floor and body['max_tokens'] == 256
        _, expected = bench.workload(0, 69)
        return httpx.Response(200, json={
            'model': body['model'], 'choices': [{'message': {'content': expected}, 'finish_reason': finish}],
            'usage': {'prompt_tokens': 1370, 'completion_tokens': output},
        })

    monkeypatch.setattr(httpx, 'Client', lambda **kw: real_client(transport=httpx.MockTransport(upstream), **kw))
    if error is None:
        bench.main()
    else:
        with pytest.raises(SystemExit):
            bench.main()
    example, summary = map(json.loads, capsys.readouterr().out.splitlines())
    assert example.get('requested_min_tokens') == floor
    assert example.get('error') == error
    assert summary['errors'] == (0 if error is None else 1)
