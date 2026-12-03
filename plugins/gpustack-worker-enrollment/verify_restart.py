"""Reproduce E9-INC-001 on a fresh offline GPUStack 2.2.3 container."""

import argparse
import asyncio
from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
from uuid import uuid4

import httpx
from verify_p1 import BASE, ENROLL, bearer, check, register, SyntheticCollector

H = '/internal/maas/worker-handoff'
R = '/v2/workers'
HB = '/v2/worker-heartbeat'
ROOT = Path('/run/e9-lab')

def require_lab():
    interfaces = {p.name for p in Path('/sys/class/net').iterdir()}
    if interfaces != {'lo'} or not os.environ.get('GPUSTACK_BOOTSTRAP_PASSWORD', '').startswith('LabOnly-'):
        raise RuntimeError('Use an offline test container with a synthetic administrator')
    if os.environ.get('MAAS_WORKER_ENROLLMENT_KEY_FILE') != '/run/e9-lab/enrollment.key':
        raise RuntimeError('Use a synthetic enrollment key from the lab directory')
@contextmanager
def admin():
    with httpx.Client(base_url=BASE, trust_env=False, timeout=8) as c:
        check(c.post('/auth/login', data={'username': 'admin', 'password': os.environ['GPUSTACK_BOOTSTRAP_PASSWORD']}))
        yield c

def peer(path, token, data=None):
    with httpx.Client(base_url=BASE, trust_env=False, timeout=8) as c:
        return c.post(path, headers=bearer(token), json=data)

def issue(rec, **extra):
    key = (ROOT / 'enrollment.key').read_text().strip()
    return peer(H, key, {'worker_id': rec['id'], 'session_id': str(uuid4()), **extra})

def view(c, worker_id):
    a = check(c.get(f'{R}/{worker_id}'))
    return {'id': a['id'], 'has_principal': a['system_principal_id'] is not None, 'state': a['state'], 'heartbeat_seen': a['heartbeat_time'] is not None}

def case(c, cl, name, permit=True):
    gpu = 'GPU-' + str(uuid4())
    key = (ROOT / 'enrollment.key').read_text().strip()
    x = check(peer(ENROLL, key, {'cluster_id': cl, 'gpu_uuid': gpu}))
    row = {'id': x['worker_id'], 'gpu': gpu, 'folder': name}
    q = view(c, row['id'])
    assert not q['has_principal'] and (not q['heartbeat_seen'])
    if permit:
        r = check(issue(row))
        row.update(session=r['session_id'], permit=r['registration_token'])
    return row

def sql(q):
    # These writes synthesize expiry and an offline active peer in the throwaway DB.
    return subprocess.check_output(['runuser', '-u', 'postgres', '--', 'psql', '-d', 'gpustack', '-XAtqc', q], text=True).strip()

def payload(row):
    status = SyntheticCollector(ROOT / row['folder'], row['gpu']).timed_collect()
    return {**status.model_dump(mode='json'), 'name': row['gpu'], 'external_id': row['gpu'], 'labels': {}}

def current(row):
    return ROOT / row['folder'] / 'worker_token'

def only_status(res):
    try:
        detail = res.json().get('detail')
    except (ValueError, AttributeError):
        detail = None
    return {'code': res.status_code, 'reason': detail if isinstance(detail, str) and len(detail) <= 120 else None}

async def setup():
    with admin() as c:
        assert check(c.get('/version'))['version'] == 'v2.2.3'
        clusters = check(c.get('/v2/clusters'))['items']
        assert len(clusters) <= 1
        if not clusters:
            cl = check(c.post('/v2/clusters', json={'name': 'e9-b4-isolated', 'provider': 'Docker'}))['id']
        else:
            cl = clusters[0]['id']
        assert cl == 1 and check(c.get(R))['items'] == []
        rows = {name: case(c, cl, name, permit=name != 'unissued') for name in ['active', 'valid', 'expired', 'unissued']}
        r = rows['active']
        w = await register(ROOT / r['folder'], r['permit'], r['gpu'], r['gpu'], r['gpu'])
        assert w['id'] == r['id']
        out = {k: view(c, r['id']) for (k, r) in rows.items()}
        assert out['active']['has_principal'] and all((not out[k]['has_principal'] for k in ('valid', 'expired', 'unissued')))
        (ROOT / 'fixture-state.json').write_text(json.dumps(rows))
        print(json.dumps({'phase': 'before restart', 'rows': out}))

async def verify():
    rows = json.loads((ROOT / 'fixture-state.json').read_text())
    with admin() as c:
        inventory = check(c.get(R))['items']
        assert {r['id']: r['name'] for r in inventory} == {r['id']: r['gpu'] for r in rows.values()}
        z = {k: view(c, r['id']) for (k, r) in rows.items()}
        assert all((z[k]['has_principal'] and z[k]['state'] == 'initializing' and (not z[k]['heartbeat_seen']) for k in ('valid', 'expired', 'unissued')))
        e = rows['expired']
        sql("UPDATE maas_worker_handoffs SET expires_at = now() - interval '1 second' WHERE worker_id = " + str(e['id']))
        expired = only_status(peer(R, e['permit'], payload(e)))
        manual = only_status(issue(e, previous_session_id=e['session'], fence_receipt='lab-proof-never-connected'))
        automatic = only_status(issue(e, gpu_uuid=e['gpu'], automatic=True))
        never = only_status(issue(rows['unissued']))
        v = rows['valid']
        fresh = peer(R, v['permit'], payload(v))
        valid_result = only_status(fresh)
        assert fresh.status_code == 200 and fresh.json()['id'] == v['id']
        replay = only_status(peer(R, v['permit'], payload(v)))
        assert replay['code'] == 403
        a = rows['active']
        old = current(a).read_text().strip()
        hb = peer(HB, old)
        assert hb.status_code == 204
        sql("UPDATE workers SET state='NOT_READY', heartbeat_time=(CURRENT_TIMESTAMP AT TIME ZONE 'UTC') - interval '1 hour' WHERE id=" + str(a['id']))
        permit = check(issue(a, previous_session_id=a['session'], fence_receipt='isolated-prior-session-ended'))['registration_token']
        w = await register(ROOT / 'reconnected', permit, a['gpu'], a['gpu'], a['gpu'])
        assert w['id'] == a['id']
        new = (ROOT / 'reconnected' / 'worker_token').read_text().strip()
        assert new != old and peer(HB, old).status_code == 401 and (peer(HB, new).status_code == 204)
        assert peer(R, permit, payload(a)).status_code == 403
        assert expired['code'] == 403
        assert manual['code'] == automatic['code'] == never['code'] == 409
        print(json.dumps({
            'phase': 'after restart',
            'principal_created_before_registration': sum(z[k]['has_principal'] for k in ('valid', 'expired', 'unissued')),
            'valid_first_registration': valid_result,
            'same_id_when_accepted': True,
            'valid_permit_replay': replay,
            'expired_first_registration': expired,
            'expired_manual_reissue': manual,
            'expired_auto_reissue': automatic,
            'never_issued_first_permit': never,
            'active_heartbeat_after_restart': 204,
            'same_gpu_active_handoff': True,
            'old_credential': 401,
            'new_credential': 204,
            'handoff_permit_replay': 403,
        }))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=('setup', 'verify'))
    args = parser.parse_args()
    require_lab()
    os.umask(0o077)
    asyncio.run({'setup': setup, 'verify': verify}[args.phase]())
