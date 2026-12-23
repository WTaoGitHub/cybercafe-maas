"""Read one bounded Docker log window from stdin. See docs/framework/MAAS-LOGGING.md §6."""
import argparse
from datetime import datetime
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
if __name__ == '__main__':
    sys.path.insert(0, str(ROOT))

from maas_platform import diagnostics as d

MAX_MATCHES = 200
SOURCES = frozenset(p.name for p in (ROOT / 'maas_platform').glob('*.py') if not p.is_symlink())
_TIMESTAMP = re.compile(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z', re.ASCII)
_CAPACITY = re.compile(
    r'(?:INFO:(?:\s+|(?:uvicorn\.error\.capacity_admission|maas_platform\.capacity_observe):))?'
    r'(capacity_admission|capacity_transport|capacity_published) (\{.*\})')
_TIMEOUT = re.compile(
    r'(?:WARNING:(?:\s+|(?:maas\.api|maas_platform\.chat_stream):))?'
    r'sync_timeout request=(\S+) (?:model=\S{1,128} )?phase=(connect|first_output|idle|total) '
    r'code=(UPSTREAM_CONNECT_FAILED|UNKNOWN_BACKEND_ACTIVITY)')
_REQUIRED = {
    d.PUBLISHED: {'generation', 'pools', 'global'},
    d.ADMISSION: {'decision', 'gate', 'decision_at'},
    d.TRANSPORT: {'gate', 'start_at', 'attempt_ref'},
    'task_submitted': {'request_id', 'task_id', 'created'},
    'task_claimed': {'task_id', 'attempt_ref'},
    'task_deferred': {'task_id', 'attempt_ref'},
    'sync_settled': {'request_id'},
    'task_settled': {'task_id'},
    'operation_failed': {'code', 'stage'},
    'log_dropped': {'count', 'reason'},
}


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, '请提供且只提供一个格式正确的请求号、任务号或执行摘要。\n')


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def _parse(line):
    header = {}
    if line.startswith('{'):
        fields = json.loads(line, object_pairs_hook=_unique)
        header = {key: fields.pop(key) for key in ('v', 'ts', 'role', 'level', 'event')}
        event = header['event']
        if (type(header['v']) is not int or header['v'] != 1 or header['role'] not in d.ROLES
                or header['level'] not in ('INFO', 'WARNING', 'ERROR')
                or not _TIMESTAMP.fullmatch(header['ts'])):
            raise ValueError
        datetime.fromisoformat(header['ts'][:-1])
    elif match := _CAPACITY.fullmatch(line):
        event, payload = match.groups()
        fields = json.loads(payload, object_pairs_hook=_unique)
    elif match := _TIMEOUT.fullmatch(line):
        request, phase, code = match.groups()
        if not d.IDS['request_id'].fullmatch(request):
            raise ValueError
        return dict(event='sync_timeout', request_id=request, timeout_phase=phase, code=code)
    else:
        raise ValueError

    if type(fields) is not dict or not _REQUIRED.get(event, set()) <= fields.keys():
        raise ValueError
    if header and event != d.PUBLISHED and len(line.encode()) + 1 > d.LIMIT:
        raise ValueError
    # The offline reader has no trusted deployment catalog. Validate shape but
    # never echo names from untrusted input, even if they look like safe labels.
    for key in ('model', 'pool'):
        if key in fields and not (key == 'pool' and fields[key] is None):
            if not isinstance(fields[key], str) or not 1 <= len(fields[key]) <= 128:
                raise ValueError
    pools = fields.get('pools', {})
    if not isinstance(pools, dict) or len(pools) > d.MAX_POOLS:
        raise ValueError
    names = pools.keys() if event == d.PUBLISHED else (fields.get('pool'),)
    row = d.snapshot(event, fields, (fields.get('model'),), names, sources=SOURCES)
    for key in ('model', 'pool', 'pools'):
        row.pop(key, None)
    return {**header, 'event': event, **row}


def trace(source, key, target):
    count = 0
    incomplete = mapped = truncated = False
    try:
        while line := source.readline(d.PUBLISHED_LIMIT + 1):
            if len(line) > d.PUBLISHED_LIMIT or not line.endswith(b'\n'):
                incomplete = True
                while line and not line.endswith(b'\n'):
                    line = source.readline(d.PUBLISHED_LIMIT + 1)
                continue
            try:
                row = _parse(line.decode().rstrip('\r\n'))
            except (ValueError, KeyError, TypeError, RecursionError, OverflowError):
                incomplete = True
                continue
            if row['event'] == 'log_dropped':
                incomplete = True
            if row.get(key) != target:
                continue
            if count >= MAX_MATCHES:
                truncated = True
                continue
            print(json.dumps(row, separators=(',', ':')))
            count += 1
            if sum(row.get(k) is not None for k in d.IDS) >= 2:
                mapped = True
    except OSError:
        incomplete = True
    if truncated:
        print('证据不全，匹配输出已截断，请缩小时间窗。', file=sys.stderr)
    elif incomplete or not mapped:
        print('证据不全，请检查输入、时间窗、容器及关联标识。未查到不能推断未执行。', file=sys.stderr)
    return int(incomplete or truncated or not mapped)


def main():
    parser = Parser(allow_abbrev=False, description='从标准输入按一个精确标识查询 MaaS 脱敏摘要。')
    group = parser.add_mutually_exclusive_group(required=True)
    for key in d.IDS:
        group.add_argument('--' + key.replace('_', '-'), action='append')
    args = vars(parser.parse_args())
    key, values = next((k, v) for k, v in args.items() if v is not None)
    if len(values) != 1 or not d.IDS[key].fullmatch(values[0]):
        parser.error('')
    return trace(sys.stdin.buffer, key, values[0])


if __name__ == '__main__':
    sys.exit(main())
