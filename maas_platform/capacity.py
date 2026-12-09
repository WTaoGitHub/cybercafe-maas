"""Model-independent capacity policy and calculation for observed GPUStack topology."""
from collections import Counter, defaultdict
from hashlib import sha256
import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, StringConstraints, model_validator

from .adapters import supports_async, supports_sync
from .replica_resources import positive_bytes


Name = Annotated[str, StringConstraints(min_length=1, max_length=128, pattern=r'^\S+$')]
Percent = Annotated[int, Field(ge=0, le=100)]
GPU = Annotated[str, StringConstraints(pattern=r'^GPU-[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$')]


class ReplicaRoute(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    route_id: PositiveInt
    model_id: PositiveInt
    gpu_uuid: GPU


class Pool(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    cluster_id: PositiveInt
    model_id: PositiveInt
    owner_principal_id: PositiveInt
    routes: dict[Name, PositiveInt] = Field(min_length=1)
    gpu_names: list[Annotated[str, StringConstraints(min_length=1)]] = Field(default_factory=list)
    slots_per_replica: PositiveInt = 1
    ready_slots_per_replica: PositiveInt = 1
    hard_limit: PositiveInt | None = None
    queue_limit: PositiveInt
    sync_percent: Percent = 0
    guard_backend_version: Name | None = None
    gateway_verified: bool = False
    replica_routes: dict[Name, ReplicaRoute] = Field(default_factory=dict)
    shared_gpu_vram_bytes: PositiveInt | None = None

    @model_validator(mode='after')
    def unique_pins(self):
        pins = list(self.replica_routes.values())
        if self.guard_backend_version and (not self.gateway_verified or pins):
            raise ValueError('Guard-only aggregate requires a verified aggregate route')
        if pins and (not self.gateway_verified or self.model_id not in {pin.model_id for pin in pins}
                     or len({pin.route_id for pin in pins}) != len(pins)
                     or len({pin.model_id for pin in pins}) != len(pins)
                     or len({pin.gpu_uuid for pin in pins}) != len(pins)):
            raise ValueError('GPU isolation requires verified, distinct deployments, routes and GPUs')
        return self


class Policy(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    replica_source: Literal['gpustack_ready', 'verified_topology'] | None = None
    global_limit: PositiveInt | None = None
    sync_percent: Percent = 0
    pools: dict[Name, Pool] = Field(min_length=1)
    # Each layout is an exact, jointly tested set of replicas on one GPU model.
    shared_gpu_layouts: dict[str, list[dict[Name, PositiveInt]]] = Field(default_factory=dict)
    shared_gpu_vram_budgets: dict[str, PositiveInt] = Field(default_factory=dict)

    @property
    def uses_ready_replicas(self):
        if self.replica_source is None:
            return self.global_limit is None
        return self.replica_source == 'gpustack_ready'

    @model_validator(mode='after')
    def unique_bindings(self):
        if self.uses_ready_replicas and self.global_limit is not None:
            raise ValueError('GPUStack ready capacity follows the sum of model limits')
        if not self.uses_ready_replicas and 'sync_percent' not in self.model_fields_set:
            raise ValueError('Verified topology requires a global sync_percent')
        aliases, routes, models, pinned_names = set(), set(), set(), set()
        for pool in self.pools.values():
            if not self.uses_ready_replicas and pool.ready_slots_per_replica > 1:
                raise ValueError('ready_slots_per_replica above 1 requires GPUStack ready capacity')
            if not self.uses_ready_replicas and not pool.gpu_names:
                raise ValueError('Verified topology requires GPU names')
            deployments = {pool.model_id, *(pin.model_id for pin in pool.replica_routes.values())}
            route_ids = {*pool.routes.values(), *(pin.route_id for pin in pool.replica_routes.values())}
            if (models.intersection(deployments) or aliases.intersection(pool.routes) or routes.intersection(route_ids)
                    or pinned_names.intersection(pool.replica_routes)):
                raise ValueError('An alias, route or deployment cannot be assigned to multiple pools')
            models.update(deployments)
            aliases.update(pool.routes)
            routes.update(route_ids)
            pinned_names.update(pool.replica_routes)
        for layouts in self.shared_gpu_layouts.values():
            for layout in layouts:
                if not layout.keys() <= self.pools.keys() or sum(layout.values()) < 2:
                    raise ValueError('Shared GPU layouts require at least two replicas of configured pools')
        return self


def catalog_routes(policy, catalog):
    names = {}
    for pool in policy.pools.values():
        for alias, route_id in pool.routes.items():
            model = catalog.get(alias, {})
            name = model.get('upstream_model')
            if not isinstance(name, str) or not name or names.get(route_id, name) != name:
                raise ValueError('Capacity route is absent or inconsistent in the model catalog')
            if not policy.uses_ready_replicas and (pool.replica_routes or pool.guard_backend_version) and model.get('execution_guard') is not True:
                raise ValueError('GPU isolation requires execution guards on every logical alias')
            names[route_id] = name
        if not policy.uses_ready_replicas and pool.guard_backend_version and len({names[r] for r in pool.routes.values()}) != 1:
            raise ValueError('Guard-only aliases must use the same upstream route')
    if policy.uses_ready_replicas:
        return names
    for pool in policy.pools.values():
        for name, pin in pool.replica_routes.items():
            if names.get(pin.route_id, name) != name or any(
                    other_id != pin.route_id and upstream == name for other_id, upstream in names.items()):
                raise ValueError('Pinned route conflicts with the model catalog')
            names[pin.route_id] = name
    return names


def policy_hash(policy, names, source):
    if policy.uses_ready_replicas:
        fields = {'cluster_id', 'model_id', 'owner_principal_id', 'routes', 'queue_limit', 'sync_percent'}
        encoded = {'replica_source': 'gpustack_ready', 'sync_reservation': 'per_pool_capped_single_slot_priority',
                   'pools': {key: pool.model_dump(include=fields) for key, pool in policy.pools.items()}}
        # Keep the existing revision for pools that retain one slot per ready replica.
        for key, pool in policy.pools.items():
            if pool.ready_slots_per_replica > 1:
                encoded['pools'][key]['ready_slots_per_replica'] = pool.ready_slots_per_replica
    else:
        encoded = policy.model_dump(exclude={'replica_source'})
        if not encoded['shared_gpu_vram_budgets']:
            del encoded['shared_gpu_vram_budgets']
        for pool in encoded['pools'].values():
            del pool['ready_slots_per_replica']
            if pool['guard_backend_version'] is None:
                del pool['guard_backend_version']
            if not pool['replica_routes']:
                del pool['replica_routes']
            if pool['shared_gpu_vram_bytes'] is None:
                del pool['shared_gpu_vram_bytes']
    return sha256(json.dumps([encoded, names, source], sort_keys=True).encode()).hexdigest()


def bind_capacity_catalog(policy, catalog):
    names = catalog_routes(policy, catalog)
    if not policy.uses_ready_replicas:
        return policy, names
    pools = {}
    for key, pool in policy.pools.items():
        drivers = {catalog[alias].get('driver') for alias in pool.routes}
        percent = 0
        if any(supports_sync(driver) for driver in drivers):
            percent = min(20, pool.sync_percent) if any(supports_async(driver) for driver in drivers) else 100
        pools[key] = pool.model_copy(update={'sync_percent': percent})
    return policy.model_copy(update={'pools': pools}), names


def limits(total, percent, *, single_slot_priority=False):
    if single_slot_priority and total == 1 and 0 < percent < 100:
        return {'total': 1, 'sync_reserved': 0, 'async_limit': 1, 'sync_priority': True}
    reserve = (total * percent + 99) // 100
    result = {'total': total, 'sync_reserved': reserve, 'async_limit': total - reserve}
    if single_slot_priority:
        result['sync_priority'] = False
    return result


def global_pool_limits(pools, cap=None):
    total = sum(pool['total'] for pool in pools)
    if cap is not None:
        total = min(total, cap)
    # An idle sync-only pool must not consume a shared slot when the site is capped.
    shared_reserve = sum(pool['sync_reserved'] for pool in pools if pool['async_limit'])
    async_limit = min(sum(pool['async_limit'] for pool in pools), max(0, total - shared_reserve))
    return {'total': total, 'sync_reserved': total - async_limit, 'async_limit': async_limit}


def ready_replica_budget(policy, models):
    """Budget verified slots per reported ready replica, shared by deployment aliases."""
    pools = {}
    for key, pool in policy.pools.items():
        model = models.get(pool.model_id, {})
        count = model.get('ready_replicas')
        if model.get('cluster_id') != pool.cluster_id or model.get('owner_principal_id') != pool.owner_principal_id:
            count, reason = 0, 'binding_unverified'
        elif type(count) is not int or count < 0:
            count, reason = 0, 'readiness_unavailable'
        else:
            reason = 'ready' if count else 'no_ready_replica'
        raw_total = count * pool.ready_slots_per_replica
        pools[key] = dict(limits(raw_total, pool.sync_percent, single_slot_priority=True),
                          ready_replicas=count, ready_slots_per_replica=pool.ready_slots_per_replica,
                          raw_total=raw_total, reason=reason, model_id=pool.model_id,
                          aliases=sorted(pool.routes), queue_limit=pool.queue_limit)
        if reason == 'no_ready_replica' and type(model.get('replicas')) is int and model['replicas'] == 0:
            pools[key]['explicitly_stopped'] = True
    return {'source': 'gpustack_ready', 'pools': pools,
            'global': global_pool_limits(pools.values())}


def route_state(route_id, model_id, pool, names, routes, by_route):
    route = routes.get(route_id, {})
    targets = by_route[route_id]
    if ((route.get('effective_name') or route.get('name')) != names[route_id]
            or route.get('owner_principal_id') != pool.owner_principal_id or len(targets) != 1):
        return 'binding_unverified'
    target = targets[0]
    if (target.get('model_id') != model_id or target.get('provider_id') is not None
            or target.get('overridden_model_name') is not None or target.get('fallback_status_codes')):
        return 'binding_unverified'
    if target.get('state') != 'active' or target.get('weight', 0) <= 0:
        return 'route_unavailable'
    return 'no_eligible_replica'


def fits_gpu_vram(policy, gpu, worker, occupants):
    """Check the full workload on the card, including instances still starting."""
    name, index = gpu['name'], gpu['index']
    memory, reserved = gpu.get('memory'), worker.get('system_reserved')
    try:
        available = positive_bytes(memory['total'])
        reserve = reserved['vram']
        if type(reserve) is not int or reserve < 0:
            return False
        budget = min(policy.shared_gpu_vram_budgets[name], available - reserve)
        allocated = 0
        for key, instance in occupants:
            pool = policy.pools.get(key)
            if (not pool or not pool.shared_gpu_vram_bytes or name not in pool.gpu_names
                    or instance.get('gpu_indexes') != [index]
                    or (instance.get('distributed_servers') or {}).get('subordinate_workers')):
                return False
            claims = instance['computed_resource_claim']['vram']
            if not isinstance(claims, dict) or len(claims) != 1:
                return False
            allocated += max(pool.shared_gpu_vram_bytes,
                             positive_bytes(claims.get(str(index), claims.get(index))))
        return allocated <= budget
    except (KeyError, TypeError, ValueError):
        return False


def ready_candidates(policy, names, workers, models, instances, routes, targets):
    """Return instance identities and reasons from a complete native observation."""
    by_route = defaultdict(list)
    for target in targets.values():
        by_route[target['route_id']].append(target)
    by_model = {}
    pins = {}
    for key, pool in policy.pools.items():
        by_model[pool.model_id] = key
        for route, pin in pool.replica_routes.items():
            by_model[pin.model_id] = key
            pins[pin.model_id] = (route, pin)
    devices = {}
    identities = Counter()
    locations = Counter()
    for worker_id, worker in workers.items():
        for gpu in (worker.get('status') or {}).get('gpu_devices') or []:
            location = (worker_id, gpu['index'])
            locations[location] += 1
            uuid = gpu.get('uuid')
            if isinstance(uuid, str) and uuid:
                devices[location] = gpu
                identities[uuid] += 1

    occupants = defaultdict(list)
    replicas = Counter()
    placements = {}
    for ident, instance in instances.items():
        replicas[instance['model_id']] += 1
        indexes = instance.get('gpu_indexes') or []
        keys = [(instance.get('worker_id'), index) for index in indexes]
        for key in keys:
            # Count other deployments and starting instances as potential co-tenants.
            occupants[key].append((by_model.get(instance['model_id']), instance))
        peers = (instance.get('distributed_servers') or {}).get('subordinate_workers') or []
        for peer in peers:
            for index in peer.get('gpu_indexes') or []:
                occupants[peer.get('worker_id'), index].append((None, peer))
        if len(keys) == 1 and not peers and instance['state'] == 'running':
            placements[ident] = keys[0]

    candidates = {key: {} for key in policy.pools}
    reasons = {}
    for key, pool in policy.pools.items():
        model = models.get(pool.model_id, {})
        if model.get('cluster_id') != pool.cluster_id or model.get('owner_principal_id') != pool.owner_principal_id:
            reasons[key] = 'binding_unverified'
        else:
            states = set() if pool.replica_routes else {
                route_state(route_id, pool.model_id, pool, names, routes, by_route)
                for route_id in pool.routes.values()
            }
            reasons[key] = next((reason for reason, applies in (
                ('binding_unverified', 'binding_unverified' in states),
                ('gateway_unverified', not pool.gateway_verified),
                ('route_unavailable', 'route_unavailable' in states),
            ) if applies), 'no_eligible_replica')

    card_fits, blocked_routes = {}, set()
    for ident, location in placements.items():
        instance = instances[ident]
        key = by_model.get(instance['model_id'])
        if key is None or reasons[key] != 'no_eligible_replica':
            continue
        worker = workers.get(location[0], {})
        gpu = devices.get(location)
        if (worker.get('cluster_id') != policy.pools[key].cluster_id or worker.get('state') != 'ready'
                or worker.get('unreachable') or (worker.get('maintenance') or {}).get('enabled')
                or not gpu or gpu.get('name') not in policy.pools[key].gpu_names
                or locations[location] != 1 or identities[gpu['uuid']] != 1):
            continue
        assigned = occupants[location]
        name = gpu['name']
        if name in policy.shared_gpu_vram_budgets:
            if location not in card_fits:
                card_fits[location] = fits_gpu_vram(policy, gpu, worker, assigned)
            if not card_fits[location]:
                # A pooled route can still reach this instance on the rejected card.
                if not policy.pools[key].replica_routes:
                    blocked_routes.add(key)
                continue
        elif len(assigned) > 1 and Counter(pool for pool, _ in assigned) not in policy.shared_gpu_layouts.get(name, []):
            continue
        binding = (location[0], gpu['uuid'], instance.get('created_at'),
                   instance.get('last_restart_time'), instance.get('restart_count'))
        if instance['model_id'] in pins:
            route, pin = pins[instance['model_id']]
            pool = policy.pools[key]
            model = models.get(pin.model_id, {})
            canonical = models[pool.model_id]
            selector = model.get('gpu_selector') or {}
            if (gpu['uuid'] != pin.gpu_uuid or replicas[pin.model_id] != 1
                    or model.get('replicas') != 1 or model.get('distributed_inference_across_workers')
                    or model.get('generic_proxy') or routes.get(pin.route_id, {}).get('generic_proxy')
                    or model.get('cluster_id') != pool.cluster_id
                    or model.get('owner_principal_id') != pool.owner_principal_id
                    or selector.get('gpus_per_replica') != 1
                    or selector.get('gpu_ids') != [f"{worker.get('name')}:{gpu.get('type')}:{location[1]}"]
                    or any(model.get(field) != canonical.get(field) for field in
                           ('source', 'local_path', 'huggingface_repo_id', 'huggingface_filename',
                            'model_scope_model_id', 'model_scope_file_path', 'backend', 'backend_version',
                            'backend_parameters', 'image_name', 'run_command'))
                    or route_state(pin.route_id, pin.model_id, pool, names, routes, by_route) != 'no_eligible_replica'):
                continue
            binding += (route,)
        candidates[key][ident] = binding
    for key in blocked_routes:
        candidates[key].clear()
        reasons[key] = 'gpu_budget_unverified'
    return candidates, reasons


class Capacity:
    """Shrink on the first complete observation, grow across two distinct readings."""

    def __init__(self, policy, settle, ttl):
        self.policy, self.settle, self.ttl = policy, settle, ttl
        self.observed = None
        self.active = set()
        self.pending = {}

    def interrupted(self):
        self.pending.clear()

    def update(self, observed, candidates, reasons, proofs=None):
        if self.observed is not None:
            if observed <= self.observed:
                raise ValueError('Out-of-order capacity observation')
            if observed - self.observed >= self.ttl:
                self.active.clear()
                self.pending.clear()
        self.observed = observed
        active, pending, pools = set(), {}, {}
        for key, pool in self.policy.pools.items():
            ready = []
            if pool.guard_backend_version and (not proofs or not proofs.get(key)
                                               or candidates[key].keys() != proofs[key].keys()):
                candidates[key] = {}
                reasons[key] = 'guard_unverified'
            for ident, binding in candidates[key].items():
                marker = (key, ident, binding)
                first = self.pending.get(marker)
                if marker in self.active or (first is not None and observed - first >= self.settle):
                    active.add(marker)
                    ready.append(ident)
                else:
                    pending[marker] = observed if first is None else first
            total = len(ready) * pool.slots_per_replica
            if pool.hard_limit is not None:
                total = min(pool.hard_limit, total)
            pools[key] = dict(limits(total, pool.sync_percent),
                              aliases=sorted(pool.routes), model_id=pool.model_id, queue_limit=pool.queue_limit,
                              ready_ids=sorted(ready), pending_ids=sorted(candidates[key].keys() - set(ready)),
                              reason='ready' if ready else 'stabilizing' if candidates[key] else reasons[key])
            pools[key]['ready_gpus'] = {str(i): candidates[key][i][1] for i in ready}
            if pool.guard_backend_version:
                # Include reachable processes still in the stabilization window.
                pools[key]['route_gpus'] = sorted({candidates[key][i][1] for i in candidates[key]})
                pools[key]['guard_topology'] = {
                    'deployment': pool.model_id, 'version': pool.guard_backend_version,
                    'routes': sorted(set(pool.routes.values())),
                    'instances': {str(i): [process, candidates[key][i][1]]
                                  for i, process in (proofs or {}).get(key, {}).items() if i in candidates[key]}}
                pools[key]['processes'] = {proofs[key][i]: candidates[key][i][1] for i in ready}
            if pool.replica_routes:
                pools[key]['replica_routes'] = {candidates[key][ident][-1]: candidates[key][ident][1] for ident in ready}
        self.active, self.pending = active, pending
        total = sum(pool['total'] for pool in pools.values())
        if self.policy.global_limit is not None:
            total = min(self.policy.global_limit, total)
        return {'global': limits(total, self.policy.sync_percent), 'pools': pools,
                'isolation_policy': {'sync_percent': self.policy.sync_percent, 'global_limit': self.policy.global_limit,
                    'pools': {k: {'slots': p.slots_per_replica, 'limit': p.hard_limit, 'sync_percent': p.sync_percent}
                              for k,p in self.policy.pools.items()}}}
