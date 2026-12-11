"""Bounded public chat throughput test using synthetic ticket extraction.

Requires Python 3.10+ and httpx. Run --help. Supply the HTTPS endpoint and
key file explicitly. First use probe, then calibrate, then load with identical
workload options. Use round for one independent 16-client window. Example (set URL, MODEL and KEY_FILE locally):

    python benchmark_public_chat.py calibrate --url "$URL" --model "$MODEL" --key-file "$KEY_FILE" --run sample

For the variable-length scenario, run round32 with the same required options.
It uses 32 clients and checks 1300–1500 input and 180–256 output tokens per
successful request. Use --disable-thinking for explicit no-thinking requests.
Use --min-tokens 180 to send a generation floor and check each successful
response's reported completion token count. The output budget is 256 tokens.
The 10–14 item reference answers naturally finish at 180–252 tokens including
the stop token. A floor of 180 uses at least 11 items (about 198 tokens).
This workload requires a verbatim answer ending with stop, so it can test
floors up to 251. Qwen also accepts larger floors within its output budget.
The LAN client can use HTTP on loopback when running on the MaaS control host.
Both round and round32 warm up for 30 s and measure 120 s.

Replace calibrate with load after calibration passes. Each JSON output line is
a request or phase summary. Save stdout privately for log correlation. Three
16-client rounds each warm up for 30 seconds and measure for 120 seconds.
Throughput counts completions inside the window; latency uses requests started
inside the window, including those drained after the window closes.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import math
from pathlib import Path
import random
import re
import statistics
import threading
import time
import uuid

import httpx


TOKENS_PER_ITEM = 18  # Measured for these fixed Qwen extraction tickets.


def workload(sample, rows, items=10):
    rng = random.Random(sample)
    chosen = range(rows - items, rows)
    notes, wanted = [], []
    for i in range(rows):
        noun = rng.choice(['printer', 'router', 'sensor', 'monitor', 'scanner'])
        place = rng.choice(['north', 'south', 'east', 'west'])
        sentence = f'The {place} office {noun} passed inspection and is ready for use after the scheduled maintenance check.'
        notes.append(('ITEM ' if i in chosen else 'NOTE ') + sentence)
        if i in chosen:
            wanted.append(sentence)
    count = {10: 'ten', 11: 'eleven', 12: 'twelve', 13: 'thirteen', 14: 'fourteen'}[items]
    prompt = f'Copy the final {count} ITEM sentences verbatim, starting with The. Omit the ITEM labels. Return only the {count} sentences in order.\n' + '\n'.join(notes)
    return prompt, ' '.join(wanted)


def ticket_for_sample(sample, rows, minimum_items, variable):
    if variable:
        row_counts = (67, 70, 73, 76)
        rows = row_counts[sample % len(row_counts)]
        items = 10 + (sample // len(row_counts)) % 5
        return workload(sample, rows, max(items, minimum_items))
    return workload(sample, rows or 69, minimum_items)


def emit(row):
    print(json.dumps(row, separators=(',', ':')), flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('mode', choices=['probe', 'calibrate', 'load', 'round', 'round32'])
    p.add_argument('--url', required=True)
    p.add_argument('--model', required=True)
    p.add_argument('--key-file', type=Path, required=True)
    p.add_argument('--rows', type=int, help='fixed workload only (default: 69)')
    p.add_argument('--run', required=True)
    p.add_argument('--disable-thinking', action='store_true')
    p.add_argument('--min-tokens', type=int, help='Qwen token floor for these extraction tickets (0–251)')
    a = p.parse_args()
    if a.min_tokens is not None and not 0 <= a.min_tokens <= 256:
        p.error('--min-tokens must be between 0 and the output budget of 256')
    # Leave room for EOS. A floor equal to the ticket's natural length can mask it.
    minimum_items = max(10, (a.min_tokens or 0) // TOKENS_PER_ITEM + 1)
    if minimum_items > 14:
        p.error('This floor is valid for Qwen, but these tickets end by 252 tokens including EOS')
    if a.mode == 'round32' and a.rows is not None:
        p.error('round32 selects its own input lengths')
    if a.rows is not None and a.rows < minimum_items:
        p.error(f'--rows must include at least {minimum_items} output items for this workload')
    url = httpx.URL(a.url)
    if url.scheme != 'https' and not (url.scheme == 'http' and url.host in ('127.0.0.1', '::1')):
        p.error('HTTPS is required outside loopback')
    secret = a.key_file.read_text().strip()
    keys = re.findall(r'sk-[A-Za-z0-9_-]+', secret)
    if not keys and secret and not any(c.isspace() for c in secret):
        keys = [secret]
    if len(keys) != 1:
        p.error('Expected one API key in the key file')
    key = keys[0]
    lock = threading.Lock()
    clients = 32 if a.mode == 'round32' else 16
    limits = httpx.Limits(max_connections=clients, max_keepalive_connections=clients)
    with httpx.Client(headers={'Authorization': 'Bearer ' + key}, timeout=90,
                      trust_env=False, follow_redirects=False, limits=limits) as client:
        def phase(name, n, count=None, warm=0, duration=0):
            start = time.monotonic()
            stop = start + warm + duration
            seq = active = 0
            consecutive_failures = 0
            halted = False
            rows = []

            def worker():
                nonlocal active, seq, consecutive_failures, halted
                while True:
                    with lock:
                        now = time.monotonic()
                        if (count is not None and seq >= count) or (duration and now >= stop) or halted:
                            return
                        idx = seq
                        seq += 1
                        active += 1
                        inflight = active
                    sample = idx % 32
                    prompt, expected = ticket_for_sample(sample, a.rows, minimum_items, a.mode == 'round32')
                    rid = str(uuid.uuid4())
                    r = dict(run=a.run, phase=name, seq=idx, rid=rid, active=inflight, sent=time.time())
                    t = time.monotonic()
                    try:
                        headers = {'X-Request-ID': rid, 'User-Agent': f'chat-bench/{a.run}/{rid}'}
                        body = dict(model=a.model, messages=[dict(role='user', content=prompt)],
                                    stream=False, temperature=0, max_tokens=256)
                        if a.disable_thinking:
                            body['chat_template_kwargs'] = {'enable_thinking': False}
                        if a.min_tokens is not None:
                            body['min_tokens'] = a.min_tokens
                            r['requested_min_tokens'] = a.min_tokens
                        resp = client.post(a.url, headers=headers, json=body)
                        r.update(http=resp.status_code, response_id=resp.headers.get('x-request-id'))
                        if resp.headers.get('x-usage-id'):
                            r['usage_id'] = resp.headers['x-usage-id']
                        if resp.status_code != 200:
                            r['error'] = 'http_' + str(resp.status_code)
                            r['retry_after'] = resp.headers.get('retry-after')
                            r['detail'] = resp.text[:300].replace(key, '[redacted]')
                        else:
                            d = resp.json()
                            c = d['choices'][0]
                            content = c['message'].get('content') or ''
                            u = d['usage']
                            r.update(chat_id=d.get('id'), finish=c['finish_reason'],
                                     input=u['prompt_tokens'], output=u['completion_tokens'])
                            if a.disable_thinking:
                                message = c['message']
                                r['reasoning_returned'] = bool(message.get('reasoning_content') or message.get('reasoning') or '<think>' in content)
                            if a.min_tokens is not None and not a.min_tokens <= r['output'] <= body['max_tokens']:
                                r['error'] = 'usage_out_of_range'
                            elif r.get('reasoning_returned'):
                                r['error'] = 'unexpected_reasoning'
                            elif c['finish_reason'] != 'stop':
                                r['error'] = 'incomplete'
                            elif d['model'] != a.model:
                                r['error'] = 'model_mismatch'
                            elif ' '.join(content.split()) != expected:
                                r['error'] = 'invalid_completion' if content.strip() else 'empty_reply'
                            elif a.mode == 'round32' and not (1300 <= r['input'] <= 1500 and 180 <= r['output'] <= 256):
                                r['error'] = 'usage_out_of_range'
                    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
                        r['error'] = type(exc).__name__
                    end = time.monotonic()
                    r.update(seconds=end - t, finished=time.time(), begin_offset=t - start, end_offset=end - start)
                    with lock:
                        active -= 1
                        consecutive_failures = consecutive_failures + 1 if r.get('error') else 0
                        halted |= consecutive_failures >= 8
                        rows.append(r)
                        emit(r)
            with ThreadPoolExecutor(n) as pool:
                list(pool.map(lambda _:worker(), range(n)))
            elapsed = time.monotonic() - start
            cohort = [r for r in rows if not duration or warm <= r['begin_offset'] < warm + duration]
            complete = [r for r in rows if not r.get('error') and (not duration or warm <= r['end_offset'] < warm + duration)]
            if halted:
                emit(dict(summary=name, aborted=True, sent=len(rows), errors=sum('error' in r for r in rows)))
                raise SystemExit('Stopped after eight consecutive errors in phase')
            seconds = duration or elapsed
            times = sorted(r['seconds'] for r in cohort if not r.get('error'))
            emit(dict(summary=name, sent=len(rows), cohort=len(cohort), errors=sum('error' in r for r in cohort),
                      phase_errors=sum('error' in r for r in rows),
                      completed=len(complete), seconds=seconds, rps=len(complete)/seconds,
                      output_tps=sum(r['output'] for r in complete)/seconds,
                      input_tps=sum(r['input'] for r in complete)/seconds,
                      p50=statistics.median(times) if times else None,
                      p95=times[math.ceil(.95*len(times))-1] if times else None))
            if a.min_tokens is not None and any(r.get('error') == 'usage_out_of_range' for r in rows):
                raise SystemExit('Reported token usage outside requested range')
            return rows
        if a.mode == 'probe':
            if phase('probe', 1, 1)[0].get('error'):
                raise SystemExit('Probe failed')
        elif a.mode == 'calibrate':
            rows = phase('calibrate', 1, 10)
            expected_output = minimum_items * TOKENS_PER_ITEM
            if (any(r.get('error') or not 1301 <= r['input'] <= 1399 for r in rows)
                    or abs(statistics.mean(r['output'] for r in rows) - expected_output) > 10):
                raise SystemExit('Calibration outside requested workload')
        elif a.mode in ('round', 'round32'):
            phase(a.mode, clients, warm=30, duration=120)
        else:
            phase('warmup', 1, 3)
            phase('baseline', 1, 32)
            for n in (4, 8):
                phase(f'ramp{n}', n, n)
            for i in range(3):
                phase(f'round{i+1}', 16, warm=30, duration=120)


if __name__ == '__main__':
    main()
