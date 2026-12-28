"""Durable, per-deployment resource-Pending observation and contraction holds."""
from dataclasses import asdict
import hashlib
import json
import math
import time
from types import SimpleNamespace
from uuid import uuid4

from maas_replica_native import resource_pending, unassigned
from maas_replica_planner import placement_issue, unsupported_instance
from .replica_contract import private_json
from .replica_state import atomic_private
from .replica_targets import reserve_native_claims

OBSERVATION_SECONDS = 180
MAX_REANALYSIS_SECONDS = 60


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def minimum(rule):
    return max(1, rule.min_replicas, rule.auto_scale_down_min_replicas)


class PendingControl:
    def __init__(self, state, *, clock=time.monotonic, wall=time.time):
        self.state, self.clock, self.wall = state, clock, wall
        self.path = state.directory/'pending-control.json'
        self.session = uuid4().hex

    def interrupted(self):
        # Holds survive an observation gap, but incomplete observation cannot
        # credit time from another process or from an unavailable snapshot.
        self.session = uuid4().hex

    def read(self):
        try:
            data = private_json(self.path)
        except FileNotFoundError:
            return {'version': 1, 'scope': None, 'models': {}}
        if (not isinstance(data, dict) or data.get('version') != 1
                or not isinstance(data.get('scope'), str) or len(data['scope']) != 64
                or not isinstance(data.get('models'), dict) or len(data['models']) > 16):
            raise ValueError('Invalid pending control state')
        for key, row in data['models'].items():
            if (not key.isdecimal() or not isinstance(row, dict)
                    or row.get('phase') not in ('observing', 'reanalyzing', 'contracting', 'holding')
                    or any(type(row.get(k)) not in (int, float) or not math.isfinite(row[k])
                           or row[k] < 0 for k in ('since', 'last'))
                    or (row['phase'] == 'reanalyzing' and (
                        type(row.get('last_confirmed')) not in (int, float)
                        or not row['since'] <= row['last_confirmed'] <= row['last']))
                    or type(row.get('target')) is not int or row['target'] < 1
                    or type(row.get('expected')) is not int or row['expected'] < 0
                    or any(not isinstance(row.get(k), str) or len(row[k]) != 64 for k in ('context', 'binding'))
                    or ('retry_context' in row and (
                        not isinstance(row['retry_context'], str) or len(row['retry_context']) != 64))
                    or type(row.get('revision')) is not int or row['revision'] < 1
                    or not isinstance(row.get('session'), str) or len(row['session']) != 32
                    or not isinstance(row.get('healthy_ids'), list)
                    or any(type(i) is not int or i < 1 for i in row['healthy_ids'])
                    or len(set(row['healthy_ids'])) != len(row['healthy_ids'])
                    or (row.get('request') is not None and (not isinstance(row['request'], str) or len(row['request']) != 64))):
                raise ValueError('Invalid pending deployment state')
        return data

    def observe(self, policy, devices, models, instances, native, *, pending=None):
        rules, _ = policy.effective(None)
        now = self.clock()
        if not math.isfinite(now):
            raise ValueError('Invalid observation clock')
        scope = digest([policy.cluster, policy.owner, sorted(policy.models)])
        budgets = reserve_native_claims(devices, [SimpleNamespace(**row) for row in instances.values()])
        inventory = {key: asdict(card) for key, card in budgets.items()}
        selected = {key: [row for row in instances.values() if row['model_id'] == key] for key in rules}
        result = {}
        with self.state.locked():
            ownership = self.state.read() or {}
            data = self.read()
            # An ordinary downscale needs a durable scope even without Pending rows.
            before = digest(data)
            if data['scope'] != scope:
                if pending is not None:
                    raise ValueError('Pending contraction scope changed')
                data = {'version': 1, 'scope': scope, 'models': {}}
            for key, rule in rules.items():
                name = str(key); model = models[key]; dep = native.deployments[key]
                healthy = [ident for ident, ok in zip(dep.instance_ids, dep.healthy) if ok]
                goal = max(len(healthy), minimum(rule))
                unavailable = dep.unavailable_instance_ids
                context = digest([policy.revision, dep.binding, inventory, healthy])
                row = data['models'].get(name)
                if pending is not None:
                    if row and row['phase'] == 'reanalyzing':
                        data['models'].pop(name)
                    result[key] = {'state': 'pending_write_read_only', 'suppress': True}
                    continue
                if (placement_issue(SimpleNamespace(**model))
                        or any(unsupported_instance(SimpleNamespace(**r)) for r in selected[key])):
                    # A newly unsupported layout ends any previous shortage
                    # observation. On return to automatic placement start afresh.
                    data['models'].pop(name, None)
                    result[key] = {'state': 'unsupported_placement', 'suppress': True}
                    continue
                # A hold ignores our own Pending deletion/target events, but
                # releases on real resource/config/Ready changes or external D.
                if row and row['phase'] == 'holding':
                    if row['context'] == context and row['expected'] == dep.replicas and row['target'] == goal:
                        result[key] = {'state': 'holding', 'target': dep.replicas, 'suppress': True}
                        continue
                    row = None; data['models'].pop(name, None)
                rows = selected[key]
                pending_ids = set(dep.pending_unassigned_ids)
                pending_ids.update(dep.pending_offline_ids)
                pending_rows = [r for r in rows if r['id'] in pending_ids]
                known_reasons = all(resource_pending(r) for r in pending_rows)
                selector = model.get('worker_selector') or {}
                slots = sum(card.free_vram // rule.vram_claim_bytes for card in budgets.values()
                            if card.kind == 'cuda' and all(dict(card.labels).get(k) == v for k, v in selector.items()))
                complete = (len(rows) == dep.replicas == len(dep.instance_ids)
                            and model['ready_replicas'] == len(healthy))
                eligible = (complete and bool(pending_rows or unavailable) and known_reasons
                            and len(healthy) + len(pending_rows) + len(unavailable) == len(rows))
                max_gap = max(15, 2*policy.reconcile.interval_s+10)
                same_episode = (row and row['binding'] == dep.binding and row['revision'] == policy.revision
                                and row['session'] == self.session and 0 <= now-row['last'] <= max_gap)
                # This signature is only for crossing a native scheduler retry.
                # Normal contraction may remove one Pending on each confirmed write.
                retry_context = digest([context, dep.replicas, dep.instance_ids, ownership.get('generation')])
                last_confirmed = row.get('last_confirmed', row['last']) if row else now
                same_retry = (same_episode and row.get('retry_context') == retry_context
                              and not ownership.get('paused') and not row.get('request')
                              and now-last_confirmed <= MAX_REANALYSIS_SECONDS)
                if same_retry and complete and known_reasons and not eligible:
                    analyzing = [r for r in rows if r['state'] == 'analyzing' and unassigned(r)
                                 and not (r.get('distributed_servers') or {}).get('subordinate_workers')]
                    if analyzing and len(healthy) + len(pending_rows) + len(unavailable) + len(analyzing) == len(rows):
                        row.update(phase='reanalyzing', last=now, last_confirmed=last_confirmed)
                        result[key] = {'state': 'reanalyzing', 'observed_for_s': last_confirmed-row['since'],
                                       'qualified': False, 'suppress': True}
                        continue
                continuing = (row and row['phase'] == 'contracting' and row['context'] == context
                              and row['expected'] == dep.replicas and row['session'] == self.session
                              and same_episode)
                shortage = eligible and (len(healthy) + slots < dep.replicas or continuing)
                if not shortage:
                    data['models'].pop(name, None)
                    if pending_rows or any(r['state'] != 'running' for r in rows):
                        result[key] = {'state': 'pending_not_confirmed_resource_shortage', 'suppress_down': True}
                    continue
                base = {'phase': 'observing', 'since': now, 'last': now, 'session': self.session,
                        'target': goal, 'expected': dep.replicas, 'context': context,
                        'binding': dep.binding, 'revision': policy.revision,
                        'healthy_ids': healthy, 'request': None, 'retry_context': retry_context}
                # Already at the floor/Ready target: no native action is needed.
                if goal >= dep.replicas:
                    base['phase'] = 'holding'; data['models'][name] = base
                    result[key] = {'state': 'holding_minimum', 'target': dep.replicas, 'suppress': True}
                    continue
                if (same_episode and row['phase'] == 'contracting' and row['context'] != context):
                    same_episode = False
                if same_episode:
                    if row['phase'] == 'reanalyzing':
                        if same_retry:
                            base['since'] = now - (last_confirmed - row['since'])
                    else:
                        base['since'] = row['since']
                    if row['phase'] == 'contracting':
                        base['phase'] = 'contracting'
                elapsed = max(0, now-base['since'])
                if elapsed >= OBSERVATION_SECONDS:
                    base['phase'] = 'contracting'
                data['models'][name] = base
                result[key] = {'state': base['phase'], 'observed_for_s': elapsed, 'target': goal,
                               'qualified': base['phase'] == 'contracting', 'suppress': True}
            if digest(data) != before:
                atomic_private(self.path, data)
        return result

    def dispatch_locked(self, action, native):
        """Called with the final dispatch/ownership lock held."""
        data = self.read(); row = data['models'].get(str(action.model_id))
        if (not row or row['phase'] != 'contracting' or row['session'] != self.session
                or row['binding'] != action.binding or row['revision'] != action.revision
                or action.after < row['target'] or action.after != action.before-1):
            raise ValueError('Pending contraction changed')
        dep = native.deployments[action.model_id]
        healthy = [ident for ident, ok in zip(dep.instance_ids, dep.healthy) if ok]
        if healthy != row['healthy_ids']:
            raise ValueError('Protected Ready set changed')
        row['removable_ids'] = sorted(set(dep.instance_ids) - set(healthy))
        row['before_ids'] = list(dep.instance_ids)
        row['request'] = digest(asdict(action))
        atomic_private(self.path, data)

    def unsent_locked(self, action):
        """Release only this contraction's receipt after a proven pre-send failure."""
        data = self.read()
        row = data['models'].get(str(action.model_id))
        if row and row.get('request') == digest(asdict(action)):
            row['request'] = None
            atomic_private(self.path, data)

    def confirm(self, action, native):
        with self.state.locked():
            data = self.read(); row = data['models'].get(str(action.model_id))
            if not row or row.get('request') != digest(asdict(action)):
                return  # Ordinary writes have no contraction receipt.
            dep = native.deployments[action.model_id]
            ready = {i for i, ok in zip(dep.instance_ids, dep.healthy) if ok}
            if not set(row['healthy_ids']) <= ready:
                raise ValueError('Protected instance disappeared or lost readiness')
            if len(dep.instance_ids) != action.after or dep.replicas != action.after:
                raise ValueError('Native contraction has not converged')
            if 'before_ids' in row:
                removed = set(row['before_ids']) - set(dep.instance_ids)
                if len(removed) != 1 or not removed.issubset(row['removable_ids']):
                    raise ValueError('Native removal did not match an approved unavailable instance')
                row.pop('before_ids'); row.pop('removable_ids')
            row['expected'] = action.after; row['request'] = None
            if action.after <= row['target']:
                row['phase'] = 'holding'
            atomic_private(self.path, data)
