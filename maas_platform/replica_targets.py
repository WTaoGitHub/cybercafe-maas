"""v2 authoritative targets; legacy plugin/event planning remains additive."""
from dataclasses import replace
from copy import copy
from maas_replica_planner import plan_capacity
from maas_replica_policy import solve, summarize
from .replica_resources import resolve_resources, positive_bytes


STARTUP_RESERVE_FLOOR = 1 << 30
STARTUP_RESERVE_PERCENT = 10


def startup_free_bytes(card):
    proportional = (card.total_vram * STARTUP_RESERVE_PERCENT + 99) // 100
    reserve = max(card.reserved_vram, STARTUP_RESERVE_FLOOR, proportional)
    return min(card.free_vram, max(0, card.total_vram - card.allocated_vram - reserve))


def plan_controlled_capacity(policy, devices, models, instances, *, incremental=False):
    policy = resolve_resources(policy, models)
    devices = reserve_native_claims(devices, instances)
    planning_models = []
    for row in models:
        if row.id in policy.claims:
            row = copy(row)
            row.env = {**row.env, 'GPUSTACK_MODEL_VRAM_CLAIM': str(policy.claims[row.id])}
        planning_models.append(row)
    # Canonical numeric text is only for the legacy pure planner comparison;
    # native model fields and the eventual write payload stay unchanged.
    # Apply headroom only to new starts. Native capacity below still governs
    # contraction, including deployments that predate this admission rule.
    startup_devices = {key: replace(card, free_vram=startup_free_bytes(card))
                       for key, card in devices.items()}
    plan = plan_capacity(policy, startup_devices, planning_models, instances,
                         parallel=policy.startup.parallel_startup, incremental=incremental)
    all_rules, execution = policy.effective(None)
    blocked = plan.get('unsupported_placement', {})
    # Keep the claims reserved above. Never count a fixed deployment's memory
    # as reclaimable or include its weight when allocating the remaining pool.
    rules = {key: rule for key, rule in all_rules.items() if key not in blocked}
    cards = sorted(devices.values(), key=lambda card: (card.worker_id, card.index))
    indexes = {(card.worker_id, card.index): i for i, card in enumerate(cards)}
    selected = {model.id: model for model in models if model.id in rules}
    eligible = {key: [i for i, card in enumerate(cards) if card.kind == 'cuda'
                     and all(dict(card.labels).get(k) == v
                             for k, v in (model.worker_selector or {}).items())]
                for key, model in selected.items()}
    reclaimed = [0]*len(cards)
    proof = 'managed_claims_reclaimed'
    counts = {key: 0 for key in rules}
    for row in instances:
        if row.model_id not in rules:
            continue  # Unmanaged allocations remain in native allocated_vram.
        counts[row.model_id] += 1
        if row.state in ('error', 'unreachable') and not getattr(row, 'deleted_at', None):
            continue  # Native claims remain charged. No capacity to reclaim from these rows.
        allocation = row.gpu_indexes or []
        distributed = getattr(row, 'distributed_servers', None)
        if (getattr(row, 'deleted_at', None) or row.state not in (
                'running', 'scheduled', 'initializing', 'downloading', 'starting', 'pending')
                or (distributed is not None and (not isinstance(distributed, dict)
                    or bool(distributed.keys() - {'mode', 'download_model_files', 'subordinate_workers'})
                    or distributed.get('subordinate_workers') not in (None, [])))):
            proof = 'allocation_unsettled'; break
        if not allocation and row.worker_id is None and row.state == 'pending':
            continue  # No placement to reclaim; it is not additional free VRAM.
        if len(allocation) != 1 or type(row.worker_id) is not int or type(allocation[0]) is not int:
            proof = 'allocation_unsettled'; break
        at = indexes.get((row.worker_id, allocation[0]))
        if at is None:
            continue  # An absent/non-ready card contributes no usable capacity.
        claim = rules[row.model_id].vram_claim_bytes
        resource = getattr(row, 'computed_resource_claim', None)
        if resource is None:
            if proof == 'managed_claims_reclaimed':
                proof = 'runtime_claim_unavailable'
            continue
        try:
            vram = resource['vram']
            if not isinstance(vram, dict) or len(vram) != 1:
                raise ValueError('Unsupported allocation')
            old_claim = positive_bytes(vram.get(str(allocation[0]), vram.get(allocation[0])))
        except (TypeError, KeyError, ValueError):
            proof = 'allocation_unsettled'; break
        if old_claim != claim and proof == 'managed_claims_reclaimed':
            proof = 'mixed_resource_claims'
        reclaimed[at] += old_claim
    if any(counts[key] > selected[key].replicas for key in rules):
        proof = 'allocation_unsettled'
    if proof == 'managed_claims_reclaimed':
        # Only count bytes that native telemetry actually reports as allocated.
        # Reclaiming is a planning proof, never an allocation or placement write.
        budgets = [min(max(0, card.total_vram - card.reserved_vram),
                       card.free_vram + min(card.allocated_vram, reclaimed[i]))
                   for i, card in enumerate(cards)]
        if incremental:
            # An independent upper bound can prove shortage even if the
            # model had exclusive access to every compatible card.
            capacity = {key: min(rule.max_replicas,
                                 sum(budgets[i] // rule.vram_claim_bytes for i in eligible[key]))
                        for key, rule in rules.items()}
        else:
            capacity = solve(rules, budgets, eligible, plan['current'],
                             execution.get('solve_timeout_s', 1))
    else:
        # Unknown placement cannot justify resource-driven shrink. An explicit
        # policy cap can still correct external over-scaling, subject to health.
        # Existing allocations of an old image/spec remain charged natively.
        # Fresh starts may still use independently proven free capacity at the
        # NEW claim. Never reprice or repack old instances at the new cost.
        capacity = {key: min(plan['policy_target'][key], rules[key].max_replicas) for key in rules}
    targets = {}
    for key, count in plan['current'].items():
        if key in blocked:
            capacity[key] = targets[key] = count
            continue
        desired = min(rules[key].max_replicas, capacity[key])
        # New starts retain the existing additive/whole-pending-card proof.
        # A hypothetical repacking of current replicas never authorizes starts.
        if desired > count:
            desired = min(desired, plan['policy_target'][key])
        targets[key] = desired
    preview = summarize(all_rules, execution, targets, plan['current'],
                        plan['global_inflight'], plan['cluster_inflight'])
    return {**plan, **preview, 'capacity_target': capacity,
            'capacity_kind': 'independent_upper_bound' if incremental else 'joint_inventory',
            'downscale_capacity_proof': proof, 'target_authority': 'policy_and_current_capacity',
            'resource_claim_source': 'gpustack_model_env', 'vram_claim_bytes': policy.claims,
            'startup_vram': {'reserve_floor_bytes': STARTUP_RESERVE_FLOOR,
                             'reserve_percent': STARTUP_RESERVE_PERCENT,
                             'free_after_reserve_bytes': sum(card.free_vram for card in startup_devices.values()
                                                             if card.kind == 'cuda')}}


def reserve_native_claims(devices, instances):
    """Do not treat a delayed worker allocation counter as released memory."""
    usage = {}
    for row in instances:
        claim = getattr(row, 'computed_resource_claim', None)
        vram = claim.get('vram') if isinstance(claim, dict) else None
        if not isinstance(vram, dict):
            continue
        for index in row.gpu_indexes or []:
            if type(row.worker_id) is not int or type(index) is not int:
                continue
            try:
                amount = positive_bytes(vram.get(str(index), vram.get(index)))
            except ValueError:
                continue
            key = row.worker_id, index
            usage[key] = usage.get(key, 0) + amount
    result = {}
    for uuid, card in devices.items():
        allocated = max(card.allocated_vram, usage.get((card.worker_id, card.index), 0))
        result[uuid] = replace(card, allocated_vram=allocated,
                               free_vram=min(card.free_vram, max(0, card.total_vram-card.reserved_vram-allocated)))
    return result
