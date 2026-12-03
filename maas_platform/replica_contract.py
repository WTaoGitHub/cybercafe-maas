"""Opt-in MaaS v2 contract; the GPUStack plugin continues to accept only v1."""
from copy import deepcopy
from dataclasses import dataclass
import json
import os
import stat

from maas_replica_policy import Policy, integer


def bounded(value, low, high):
    if integer(value, low) > high:
        raise ValueError('Replica setting exceeds its bound')
    return value


def fields(raw, allowed, required=()):
    if not isinstance(raw, dict) or raw.keys() - allowed or not set(required) <= raw.keys():
        raise ValueError('Invalid replica contract fields')


@dataclass(frozen=True)
class Reconcile:
    interval_s: int = 30
    stability_s: int = 10


@dataclass(frozen=True)
class Startup:
    degraded_grace_s: int = 30
    degraded_write_interval_s: int = 60
    degraded_inflight_max: int = 1
    first_replica_fastpath: bool = False
    parallel_startup: bool = False


class ControlPolicy:
    def __init__(self, raw, *, allow_apply=False):
        if not isinstance(raw, dict) or not isinstance(raw.get('models'), dict):
            raise ValueError('Expected an object policy and managed model map')
        version = integer(raw['schema_version'], 1)
        self.schema_version = version
        self.reconcile = None
        self.startup = Startup()
        self.minimum_start_priorities = {}
        base = deepcopy(raw)
        if version == 1:
            self.pressure_mode = 'required'
        elif version == 2:
            fields(raw, {'schema_version', 'revision', 'scope', 'models', 'execution',
                         'events', 'event_overrides', 'pressure', 'reconcile', 'startup'},
                   {'scope', 'models', 'execution', 'pressure', 'reconcile'})
            fields(raw['scope'], {'cluster_id', 'owner_principal_id'},
                   {'cluster_id', 'owner_principal_id'})
            fields(raw['reconcile'], {'interval_s', 'stability_s'})
            self.reconcile = Reconcile(
                bounded(raw['reconcile'].get('interval_s', 30), 1, 300),
                bounded(raw['reconcile'].get('stability_s', 10), 0, 120))
            startup = raw.get('startup', {})
            fields(startup, {'degraded_grace_s', 'degraded_write_interval_s',
                             'degraded_inflight_max', 'first_replica_fastpath', 'parallel_startup'})
            fast = startup.get('first_replica_fastpath', False)
            parallel = startup.get('parallel_startup', False)
            if type(fast) is not bool or type(parallel) is not bool:
                raise ValueError('Startup switches must be boolean')
            self.startup = Startup(
                bounded(startup.get('degraded_grace_s', 30), 0, 300),
                bounded(startup.get('degraded_write_interval_s', 60), 1, 3600),
                bounded(startup.get('degraded_inflight_max', 1), 1, 32), fast, parallel)
            pressure = deepcopy(raw['pressure'])
            fields(pressure, {'mode', 'max_sample_age_s', 'recovery_hold_s',
                              'require_worker_coverage', 'signals'}, {'mode'})
            self.pressure_mode = pressure.pop('mode')
            if self.pressure_mode not in ('required', 'advisory', 'disabled'):
                raise ValueError('Invalid pressure mode')
            if self.pressure_mode == 'required' and fast:
                raise ValueError('Required pressure cannot bypass sampling for a first replica')
            if self.pressure_mode == 'disabled':
                if pressure:
                    raise ValueError('Disabled pressure cannot contain unused thresholds')
                base.pop('pressure')
            else:
                base['pressure'] = pressure
            execution = raw['execution']
            fields(execution, {'mode', 'scale_up_batch_max', 'max_inflight_global',
                               'max_inflight_per_cluster', 'solve_timeout_s', 'scale_down_batch_max'},
                   {'mode', 'scale_up_batch_max', 'max_inflight_global', 'max_inflight_per_cluster'})
            for key in ('scale_up_batch_max', 'max_inflight_global', 'max_inflight_per_cluster'):
                bounded(execution[key], 1, 32)
            bounded(execution.get('scale_down_batch_max', 1), 0, 32)
            if self.startup.degraded_inflight_max > min(
                    execution['max_inflight_global'], execution['max_inflight_per_cluster']):
                raise ValueError('Degraded limit cannot exceed normal startup limits')
            base['schema_version'] = 1
            # v2 costs are resolved from every fresh native model snapshot.
            # A placeholder satisfies the legacy pure policy schema; it never
            # authorizes planning when the live declaration is missing/invalid.
            for key, value in base['models'].items():
                if 'minimum_start_priority' in value:
                    self.minimum_start_priorities[int(key)] = integer(value.pop('minimum_start_priority'), 1)
                if 'vram_claim_bytes' in value:
                    integer(value['vram_claim_bytes'], 1)  # Deprecated compatibility hint.
                value['vram_claim_bytes'] = 1
            base.pop('reconcile')
            base.pop('startup', None)
        else:
            raise ValueError('Unsupported policy schema')
        self.base = Policy(base, allow_apply=allow_apply)
        if version == 2:
            for event in (None, *self.base.overrides):
                rules, _ = self.base.effective(event)
                if any(min(r.min_replicas, r.auto_scale_down_min_replicas, r.max_replicas) < 1 for r in rules.values()):
                    raise ValueError('v2 managed replica limits must stay positive')

    def __getattr__(self, name):
        return getattr(self.base, name)


def private_json(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as handle:
        mode = os.fstat(handle.fileno()).st_mode
        if not stat.S_ISREG(mode) or mode & 0o077:
            raise ValueError('Expected a private regular JSON file')
        raw = handle.read(65537)
    if len(raw) > 65536:
        raise ValueError('Private JSON exceeds size bound')
    return json.loads(raw)


class ControlPolicyFile:
    def __init__(self, path, *, allow_apply=False, observe_only=False):
        self.path, self.allow_apply = path, allow_apply
        self.observe_only = observe_only
        self.active = self.content = None

    def refresh(self):
        raw = private_json(self.path)
        # Canonical content preserves object identity for unchanged policy checks.
        content = json.dumps(raw, sort_keys=True, allow_nan=False)
        if content == self.content:
            return self.active
        if self.observe_only and raw.get('execution', {}).get('mode') == 'apply':
            # Preview the operator's active policy without changing its file or revision.
            raw['execution']['mode'] = 'observe'
        policy = ControlPolicy(raw, allow_apply=self.allow_apply)
        if self.active is not None and policy.revision <= self.active.revision:
            raise ValueError('Policy revision must increase')
        self.active, self.content = policy, content
        return policy
