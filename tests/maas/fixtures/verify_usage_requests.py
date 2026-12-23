"""Reconcile settled synthetic calls through the customer endpoint, without inference.

Use a private authenticated httpx.Client rooted above /maas/v1. For each test
X-Request-ID pass an independent list of expected receipt IDs. Use None for
each confirmed rejection without a receipt. Supply unassociated synthetic
request IDs in missing. Only use stable, run-specific groups. Never infer
expected receipt IDs from the lookup under test or from aggregate counts.

    verify(client, {shared: [first_id, second_id], rejected: [None]}, [old])

No credentials, query paths, cursors or receipt contents are returned.
"""
from collections import Counter
import re


def verify(client, expected, missing=()):
    """Check one-item pages, cache policy and equality to original receipt detail."""
    summary = dict(groups=0, final=0, no_usage=0, missing=0)
    route = '/maas/v1/usage-requests/'

    def check(ok, reason):
        if not ok:
            raise AssertionError(reason)

    def lookup(key, status, **params):
        check(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}', key), 'invalid synthetic ID')
        response = client.get(route + key, params=params)
        check(response.status_code == status, 'unexpected lookup status')
        check(response.headers.get('cache-control') == 'no-store', 'lookup cache policy')
        return response

    for key, ids in expected.items():
        check(ids and not any(n > 1 for uid, n in Counter(ids).items() if uid is not None),
              'supply distinct expected receipts')
        found = []
        params = {'limit': 1}
        for index in range(len(ids)):
            page = lookup(key, 200, **params).json()
            check(len(page['items']) == 1, 'page size')
            row = page['items'][0]
            check(row['source_type'] == 'sync' and row['model'] and row['created_at'], 'execution')
            receipt = row['usage']
            if row['status'] == 'no_usage':
                check(receipt is None, 'unexpected receipt')
                found.append(None)
            else:
                check(row['status'] == 'final' and receipt, 'expected settled execution')
                uid = receipt['id']
                check(uid in ids and re.fullmatch(r'usage_sync_[a-z0-9_]+', uid), 'receipt ID')
                detail = client.get('/maas/v1/usages/' + uid)
                check(detail.status_code == 200 and detail.json() == receipt, 'receipt mismatch')
                check(receipt['model'] == row['model'], 'model mismatch')
                found.append(uid)
            summary[row['status']] += 1
            more = index + 1 < len(ids)
            check(page['has_more'] is more, 'unexpected page count')
            cursor = page['next_cursor']
            check(bool(cursor) if more else cursor is None, 'cursor')
            params['cursor'] = cursor
        check(Counter(found) == Counter(ids), 'missing or duplicated execution')
        summary['groups'] += 1
    for key in missing:
        lookup(key, 404)
        summary['missing'] += 1
    return summary
