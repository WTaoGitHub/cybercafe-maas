import json
import sys

import httpx
import pytest

import benchmark_public_chat as bench


@pytest.mark.parametrize(('mode', 'floor', 'items', 'output', 'finish', 'error'), [
    ('probe', None, 10, 179, 'stop', None), ('probe', 0, 10, 179, 'stop', None),
    ('probe', 180, 11, 198, 'stop', None), ('calibrate', 180, 11, 198, 'stop', None),
    ('probe', 180, 11, 179, 'stop', 'usage_out_of_range'),
    ('probe', 180, 11, 256, 'length', 'incomplete'),
])
def test_ticket_output_floor(monkeypatch, tmp_path, capsys, mode, floor, items, output, finish, error):
    key_file = tmp_path / 'key'
    key_file.write_text('test_key')
    args = [mode, '--url', 'https://maas.test/chat', '--model', 'qwen3.5-9b-fp8',
            '--key-file', str(key_file), '--run', 'probe']
    if floor is not None:
        args += ['--min-tokens', str(floor)]
    monkeypatch.setattr(sys, 'argv', ['bench', *args])
    real_client = httpx.Client
    sent = []

    def upstream(request):
        body = json.loads(request.content)
        assert ('min_tokens' in body) == (floor is not None)
        assert body.get('min_tokens') == floor and body['max_tokens'] == 256
        prompt, expected = bench.workload(len(sent), 69, items)
        assert body['messages'] == [{'role': 'user', 'content': prompt}]
        sent.append(body)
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
    *examples, summary = map(json.loads, capsys.readouterr().out.splitlines())
    assert len(examples) == (10 if mode == 'calibrate' else 1)
    assert all(r.get('requested_min_tokens') == floor and r.get('error') == error for r in examples)
    assert summary['errors'] == (0 if error is None else 1)


def test_round32_raises_only_short_tickets():
    for sample in range(32):
        rows = (67, 70, 73, 76)[sample % 4]
        original_items = 10 + (sample // 4) % 5
        assert bench.ticket_for_sample(sample, None, 10, True) == bench.workload(sample, rows, original_items)
        assert bench.ticket_for_sample(sample, None, 11, True) == bench.workload(sample, rows, max(11, original_items))


@pytest.mark.parametrize('minimum', [252, 256])
def test_floor_beyond_natural_answer_length(monkeypatch, capsys, minimum):
    monkeypatch.setattr(sys, 'argv', ['bench', 'probe', '--url', 'https://maas.test/chat',
                                    '--model', 'qwen3.5-9b-fp8', '--key-file', 'unused',
                                    '--run', 'probe', '--min-tokens', str(minimum)])
    with pytest.raises(SystemExit):
        bench.main()
    assert 'valid for Qwen, but these tickets end by 252 tokens' in capsys.readouterr().err
