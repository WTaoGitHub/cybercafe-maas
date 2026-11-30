"""Match terminal task row xmin to PostgreSQL 16 WAL commits, using a bounded LSN range.

Run: python deadline_wal_latency.py terminal-rows.json < transaction-wal.txt
Input rows: [[attempts, deadline_unix_seconds, xmin_as_text], ...] for this probe only.
Use pg_waldump -r Transaction with TZ=UTC. Output contains seconds and no identifiers.
"""

import json
import re
import sys
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path


COMMIT = re.compile(r'tx:\s*(\d+)\b.*?desc:\s+COMMIT\s+(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(?:\.\d+)?) UTC\b')
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def delays(rows, records):
    wanted = {str(xid) for _, _, xid in rows}
    committed = {}
    for record in records:
        match = COMMIT.search(record)
        if match and match[1] in wanted:
            when = datetime.fromisoformat(match[2]).replace(tzinfo=timezone.utc)
            elapsed = when - EPOCH
            committed[match[1]] = Decimal(elapsed.days * 86400 + elapsed.seconds) + Decimal(elapsed.microseconds) / 1_000_000
    if committed.keys() != wanted:
        raise ValueError('Missing terminal transaction COMMIT in supplied UTC WAL range')
    result = defaultdict(list)
    for attempts, deadline, xid in rows:
        lag = committed[str(xid)] - Decimal(str(deadline))
        if lag < 0 or attempts not in (0, 1):
            raise ValueError('Expected a deadline failure with zero or one attempt')
        result['stuck' if attempts else 'queued'].append(float(lag))
    return dict(result)


if __name__ == '__main__':
    rows = json.loads(Path(sys.argv[1]).read_text(), parse_float=Decimal)
    print(json.dumps(delays(rows, sys.stdin)))
