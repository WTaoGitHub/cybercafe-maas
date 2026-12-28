"""Operator-only diskless Worker replacement. Never called from boot or MaaS."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import socket
import sys
import time
from urllib.request import Request
from uuid import UUID

from . import handoff, shutdown_events
from .client import (BootstrapError, DISKLESS_POLICY, HTTPSConfigFetcher, LocalSettings,
                     LocalState, ReleaseVerifier, SAFE_REVISION, atomic_bytes, atomic_json,
                     https_opener, read_file)
from .worker import NAME, NativeDockerWorker, run, write_env

BOOT = Path('/proc/sys/kernel/random/boot_id')
CONFIG = '/etc/maas/bootstrap.json'


def require(condition, reason):
    if not condition:
        raise BootstrapError(reason)


def compatible(old, new):
    # Only a runtime change is authorized. Code updates have their own verifier.
    allowed = {'worker_image_digest', 'gpustack_version', 'config_revision',
               'compatible_image_ids', 'worker_image_pull_policy'}
    a, b = old['manifest'], new['manifest']
    require(a['worker_name_policy'] == DISKLESS_POLICY and a['cluster_id'] == 2
            and not {'worker_runtime', 'bootstrap_update'} & (a.keys() | b.keys())
            and old['registration'] == new['registration']
            and all(a.get(k) == b.get(k) for k in (a.keys() | b.keys()) - allowed)
            and a['worker_image_digest'] != b['worker_image_digest']
            and a['gpustack_version'] != b['gpustack_version'], 'UPGRADE_SCOPE_CHANGED')


def verify_source(source, old, fingerprint):
    # After an earlier in-place upgrade the applied profile can differ from
    # the immutable boot profile. Never accept a sibling template's release.
    base = source.data['image_id']
    ids = old['manifest']['compatible_image_ids']
    if base not in ids:
        require(len(ids) == 1 and SAFE_REVISION.fullmatch(ids[0])
                and ids[0].startswith(base + '-maintenance-'), 'UPGRADE_SOURCE_CHANGED')
        source.data['image_id'] = ids[0]
    require(ReleaseVerifier().verify(source, old)['fingerprint'] == fingerprint,
            'UPGRADE_SOURCE_CHANGED')


def check_drained(get, wid, gpu, hostname, version, message):
    def rows(path):
        page = get(path)
        require(page['pagination']['total'] == len(page['items']), 'UPGRADE_INCOMPLETE_VIEW')
        return page['items']

    workers = rows('workers?me=true')
    require(len(workers) == 1, 'UPGRADE_WORKER_UNKNOWN')
    w = workers[0]
    require(w['me'] and w['id'] == wid and w['cluster_id'] == 2 and w['hostname'] == hostname
            and w['external_id'] == w['name'] == gpu and w['worker_version'] == version
            and w['state'] == 'maintenance' and not w['unreachable']
            and w['maintenance'] == {'enabled': True, 'message': message}, 'UPGRADE_WORKER_CHANGED')
    age = datetime.now(timezone.utc) - datetime.fromisoformat(w['heartbeat_time'].replace('Z', '+00:00'))
    require(-10 <= age.total_seconds() <= 90, 'UPGRADE_STALE_HEARTBEAT')
    devices = w['status']['gpu_devices']
    require(len(devices) == 1 and devices[0]['uuid'] == gpu and devices[0]['memory']['allocated'] == 0,
            'UPGRADE_GPU_BUSY')
    for resource in ('model-instances', 'cache-service-instances'):
        for item in rows(resource + '?perPage=100'):
            distributed = item.get('distributed_servers') or {}
            members = distributed.get('subordinate_workers') or []
            require(item['worker_id'] != wid and item.get('worker_name') != gpu
                    and all(m['worker_id'] != wid for m in members)
                    and not distributed.get('workloads'), 'UPGRADE_WORKER_BUSY')
    return w['heartbeat_time']


def inspect_owned(cid, image, running):
    row = json.loads(run(['docker', 'inspect', cid]))[0]
    require(row['Id'] == cid and row['Config']['Image'] == image
            and row['HostConfig']['RestartPolicy']['Name'] == 'no'
            and row['State']['Status'] == ('running' if running else 'exited'), 'UPGRADE_CONTAINER_CHANGED')
    return row['Name'].lstrip('/')


def stop(runtime, state, settings, target, metadata, args, execute):
    identity = state.read('identity.json')
    applied = state.read('applied.json')
    current = runtime.inspect()
    gpu = handoff.gpu_uuid(args.gpu)
    require(current and current['running'] and current['id'] == args.container_id
            and current['session_id'] == identity['session_id'] == applied['session_id']
            and identity['worker_id'] == applied['worker_id'] == args.worker_id
            and identity['gpu_uuid'] == applied['gpu_uuid'] == gpu
            and identity['worker_name'] == gpu and identity['cluster_id'] == 2
            and current['fingerprint'] == identity['fingerprint'] == applied['fingerprint'],
            'UPGRADE_IDENTITY_CHANGED')
    source = LocalSettings(CONFIG)
    old = json.loads(read_file(state.root/'generations'/current['fingerprint']/'config.json', secret=True))
    verify_source(source, old, current['fingerprint'])
    compatible(old, target)
    old_image = old['manifest']['worker_image_digest']
    require(inspect_owned(current['id'], old_image, True) == NAME, 'UPGRADE_CONTAINER_CHANGED')
    require(run(['docker', 'inspect', NAME + '-before-' + args.operation], optional=True) is None,
            'UPGRADE_BACKUP_EXISTS')
    runtime.validate_layout(source, old, current)
    require(runtime.check_environment(settings, target) == gpu, 'UPGRADE_GPU_CHANGED')
    layout = runtime.desired_layout(settings, target)
    require(layout['mounts'] == current['layout']['mounts'], 'UPGRADE_MOUNTS_CHANGED')
    data = Path(settings.data['worker_data_dir'])
    require(read_file(data/'external_id', secret=True).decode() == gpu
            and read_file(data/'worker_name').decode().strip() == gpu, 'UPGRADE_IDENTITY_CHANGED')
    token = read_file(data/'worker_token').decode().strip()
    opener = https_opener(settings)

    def get(path):
        req = Request(target['manifest']['server_url'] + '/v2/' + path,
                      headers={'Authorization': 'Bearer ' + token})
        with opener.open(req, timeout=6) as response:
            return json.load(response)

    heartbeat = check_drained(get, args.worker_id, gpu, args.hostname,
                              old['manifest']['gpustack_version'], args.maintenance_message)
    if not execute:
        return 'PREFLIGHT_OK'
    journal = state.root/('upgrade-' + args.operation)
    journal.mkdir(mode=0o700)
    record = dict(boot=args.boot_id, worker_id=args.worker_id, gpu=gpu, old_id=current['id'],
                  old_image=old_image, previous_session=identity['session_id'], heartbeat=heartbeat,
                  fingerprint=metadata['fingerprint'], phase='stopping')
    atomic_json(journal/'before.json', applied)
    atomic_json(journal/'identity.json', identity)
    atomic_json(journal/'operation.json', record)
    require(runtime.inspect() == current, 'UPGRADE_CONTAINER_CHANGED')
    run(['docker', 'stop', '--timeout', '15', current['id']])
    require(inspect_owned(current['id'], old_image, False) == NAME, 'UPGRADE_STOP_UNCONFIRMED')
    atomic_json(journal/'operation.json', dict(record, phase='stopped'))
    return 'STOPPED_WAIT_FOR_OFFLINE'


def start(runtime, state, settings, target, metadata, args):
    journal = LocalState(state.root/('upgrade-' + args.operation))
    record = journal.read('operation.json')
    require(record and record['phase'] == 'stopped' and record['boot'] == args.boot_id
            and record['fingerprint'] == metadata['fingerprint'] and record['worker_id'] == args.worker_id
            and record['old_id'] == args.container_id and record['gpu'] == args.gpu
            and record['previous_session'] == state.read('identity.json')['session_id'],
            'UPGRADE_JOURNAL_MISMATCH')
    require(inspect_owned(args.container_id, record['old_image'], False) == NAME, 'UPGRADE_STOP_UNCONFIRMED')
    require(run(['docker', 'inspect', NAME + '-before-' + args.operation], optional=True) is None,
            'UPGRADE_BACKUP_EXISTS')
    require(runtime.check_environment(settings, target) == args.gpu, 'UPGRADE_GPU_CHANGED')
    raw = sys.stdin.buffer.readline(128).strip()
    match = handoff.BOOT_GRANT.fullmatch(raw.decode('ascii'))
    require(match and match[1] != record['previous_session'], 'UPGRADE_MANUAL_GRANT_REQUIRED')
    grant = journal.root/'manual-grant'
    settings.data.update(worker_start_grant_file=str(grant), worker_start_automatic=False)
    atomic_bytes(grant, raw)
    try:
        permit = handoff.WorkerStartFetcher().fetch(settings, target['manifest'], args.gpu)
    finally:
        grant.unlink(missing_ok=True)
    token = handoff.check_permit(permit, 2, args.gpu, match[1], args.worker_id)
    identity = dict(journal.read('identity.json'), session_id=match[1], fingerprint=metadata['fingerprint'],
                    permit_sha256=handoff.permit_fingerprint(token))
    record.update(phase='issued', session=match[1])
    atomic_json(journal.root/'operation.json', record)
    backup = NAME + '-before-' + args.operation
    run(['docker', 'rename', args.container_id, backup])
    require(inspect_owned(args.container_id, record['old_image'], False) == backup and not runtime.inspect(),
            'UPGRADE_BACKUP_CHANGED')
    # Same native bind and GPU external ID. GPUStack rotates its own UUID and token.
    env = state.prepare(target, metadata).parent/'worker.env'
    try:
        write_env(env, target, identity, permit=token)
        runtime.create(settings, target, metadata, identity, env)
    finally:
        env.unlink(missing_ok=True)
    new = runtime.inspect()
    require(new['status'] == 'created' and new['session_id'] == match[1]
            and new['fingerprint'] == metadata['fingerprint'], 'UPGRADE_CREATE_MISMATCH')
    layout = runtime.validate_layout(settings, target, new)
    atomic_json(state.root/'identity.json', identity)
    record.update(phase='starting', new_id=new['id'])
    atomic_json(journal.root/'operation.json', record)
    run(['docker', 'start', new['id']])
    for _ in range(90):
        result = runtime.registered(settings, target, identity)
        if result:
            break
        time.sleep(1)
    require(result and inspect_owned(new['id'], target['manifest']['worker_image_digest'], True) == NAME,
            'REGISTRATION_UNCONFIRMED')
    event = shutdown_events.prepare(settings, identity, permit.get('shutdown_event_credential'))
    applied = dict(metadata, **layout, **result, session_id=match[1], gpu_uuid=args.gpu,
                   code='APPLIED', trigger='manual', shutdown_event=event['code'])
    atomic_json(state.root/'applied.json', applied)
    atomic_json(state.root/'last-result.json', applied)
    atomic_json(journal.root/'operation.json', dict(record, phase='registered'))
    return 'REGISTERED_VERIFY_CONTROL_PLANE'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('check', 'stop', 'start'))
    for name in ('operation', 'boot-id', 'container-id', 'hostname', 'gpu', 'revision', 'target-image-id',
                 'maintenance-message'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--worker-id', required=True, type=int)
    args = parser.parse_args()
    runtime = NativeDockerWorker()
    runtime.guard()
    require(SAFE_REVISION.fullmatch(args.operation) and socket.gethostname() == args.hostname
            and str(UUID(args.boot_id)) == BOOT.read_text().strip(), 'UPGRADE_HOST_MISMATCH')
    settings = LocalSettings(CONFIG)
    require(SAFE_REVISION.fullmatch(args.target_image_id)
            and args.target_image_id.startswith(settings.data['image_id'] + '-maintenance-'),
            'UPGRADE_PROFILE_INVALID')
    settings.data['image_id'] = args.target_image_id
    state = LocalState(settings.data['state_dir'])
    with state.lock():
        runtime.check_diskless_storage(settings)
        target = HTTPSConfigFetcher().fetch(settings)
        metadata = ReleaseVerifier().verify(settings, target)
        require(metadata['revision'] == args.revision and metadata['cluster_id'] == 2
                and target['manifest']['compatible_image_ids'] == [args.target_image_id],
                'UPGRADE_TARGET_MISMATCH')
        if args.action == 'start':
            return start(runtime, state, settings, target, metadata, args)
        return stop(runtime, state, settings, target, metadata, args, args.action == 'stop')


if __name__ == '__main__':
    try:
        print(main())
    except BootstrapError as exc:
        sys.exit(exc.code)
    except Exception as exc:
        sys.exit('UPGRADE_UNCONFIRMED ' + type(exc).__name__)
