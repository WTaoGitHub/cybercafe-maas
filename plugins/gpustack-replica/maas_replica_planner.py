"""Replica planning shared by the GPUStack plugin and MaaS."""
from dataclasses import dataclass
from collections import defaultdict
from time import monotonic

from maas_replica_policy import ARRIVAL_EVENTS, solve, summarize


@dataclass(frozen=True)
class Device:
    worker_id: int
    index: int
    free_vram: int
    total_vram: int
    allocated_vram: int
    reserved_vram: int
    labels: tuple
    kind: str


async def snapshot_devices(cluster_ids, workers, allocated):
    clusters = {ident: {} for ident in cluster_ids}
    unknown = set()
    owners = {}
    for worker in workers:
        cluster = worker.cluster_id
        if cluster not in clusters or worker.state != "ready" or worker.unreachable:
            continue
        if worker.maintenance and worker.maintenance.enabled:
            continue
        if worker.status is None or worker.status.gpu_devices is None:
            unknown.add(cluster)
            continue
        if not worker.status.gpu_devices:
            continue
        reserved = getattr(worker.system_reserved, "vram", None)
        usage = await allocated(worker.id)
        indexes = set()
        for device in worker.status.gpu_devices:
            uuid, index = device.uuid, device.index
            if not uuid:
                unknown.add(cluster)
                continue
            if uuid in owners:
                unknown.update((cluster, owners[uuid]))
            owners[uuid] = cluster
            total = getattr(device.memory, "total", None)
            used = usage.vram.get(index, 0)
            if (index in indexes or any(type(value) is not int or value < 0
                                       for value in (index, total, used, reserved))):
                unknown.add(cluster)
                continue
            indexes.add(index)
            clusters[cluster][uuid] = Device(
                worker.id, index, max(0, total - used - reserved), total, used, reserved,
                tuple(sorted((worker.labels or {}).items())), device.type)
    return {ident: None if ident in unknown else devices for ident, devices in clusters.items()}


def plan_snapshot(policy, event, devices, model_rows, instance_rows):
    if event not in ARRIVAL_EVENTS:
        raise ValueError("Phase one requires a confirmed GPU arrival")
    return plan_capacity(policy, devices, model_rows, instance_rows, event=event)


def placement_issue(model):
    """v2 controls automatically placed, single-GPU replicas only."""
    if getattr(model, "deleted_at", None) or getattr(model, "restarting_since", None) or getattr(model, "stale", False):
        return "deployment_transition"
    schedule = getattr(model, "scaling_schedule", None)
    if schedule is not None and (not isinstance(schedule, dict) or schedule.get("enabled") is not False):
        return "native_scaling_schedule"
    if any(getattr(model, field, None) is not None for field in ("disaggregation", "gather", "roles")):
        return "unsupported_roles"
    if model.cpu_offloading or model.distributed_inference_across_workers:
        return "offload_or_distributed"
    if getattr(model, "gpu_type_selector", None) is not None:
        return "gpu_type_selector"
    labels = model.worker_selector
    if labels is not None:
        if not isinstance(labels, dict) or not all(
                isinstance(k, str) and k.strip() and isinstance(v, str) and v.strip()
                for k, v in labels.items()):
            return "invalid_worker_selector"
        if "worker-name" in labels:
            return "fixed_worker"
    selector = model.gpu_selector
    if selector is None:
        return None
    if not isinstance(selector, dict) or selector.keys() - {"gpu_ids", "gpus_per_replica"}:
        return "invalid_gpu_selector"
    if selector.get("gpu_ids") not in (None, []):
        return "fixed_gpu"
    count = selector.get("gpus_per_replica")
    if count is not None and (type(count) is not int or count != 1):
        return "unsupported_gpu_count"
    # GPUStack 2.2.3 accepts a null ID list at zero replicas, but iterates it
    # on a positive-replica PUT. The writer may change only the replica count.
    if selector.get("gpu_ids") is None:
        return "gpu_ids_required"
    return None


def unsupported_instance(row):
    indexes = row.gpu_indexes or []
    return (bool(getattr(row, 'role', None) or getattr(row, 'group_id', None)
                 or getattr(row, 'draining_since', None)) or has_subordinates(row)
            or len(indexes) > 1 or (row.state == 'running' and not indexes))


def plan_capacity(policy, devices, model_rows, instance_rows, *, event=None, parallel=False,
                  incremental=False):
    """Pure current-capacity preview; no event or execution authority is implied."""
    rules, execution = policy.effective(event)
    models = {model.id: model for model in model_rows if model.id in rules}
    if models.keys() != rules.keys():
        raise ValueError("Managed deployment missing from snapshot")
    if any(m.cluster_id != policy.cluster or m.owner_principal_id != policy.owner
           for m in models.values()):
        raise ValueError("Managed deployment scope mismatch")
    cards = sorted(devices.values(), key=lambda card: (card.worker_id, card.index))
    indexes = {(card.worker_id, card.index): i for i, card in enumerate(cards)}
    eligible, blocked = {}, {}
    for key, model in models.items():
        if str((model.env or {}).get("GPUSTACK_MODEL_VRAM_CLAIM")) != str(rules[key].vram_claim_bytes):
            raise ValueError("GPU claim mismatch")
        if getattr(policy, "schema_version", 1) == 2:
            issue = placement_issue(model)
            if issue:
                blocked[key] = issue
                continue
        elif (model.cpu_offloading or model.distributed_inference_across_workers
              or model.gpu_selector or getattr(model, "gpu_type_selector", None)):
            raise ValueError("Unsupported placement or GPU claim mismatch")
        selector = model.worker_selector or {}
        eligible[key] = [i for i, card in enumerate(cards)
                         if card.kind == "cuda" and all(dict(card.labels).get(k) == v
                                                        for k, v in selector.items())]
    by_model = defaultdict(list)
    running = {}
    for instance in instance_rows:
        by_model[instance.model_id].append(instance)
        if (instance.model_id in models and getattr(policy, 'schema_version', 1) == 2
                and unsupported_instance(instance)):
            blocked.setdefault(instance.model_id, 'unsupported_instance')
        if not getattr(instance, 'deleted_at', None) and instance.state == "running" and instance.gpu_indexes and all(
            (instance.worker_id, index) in indexes for index in instance.gpu_indexes
        ):
            running[instance.model_id] = running.get(instance.model_id, 0) + 1
    current = {key: model.replicas for key, model in models.items()}
    budgets = [card.free_vram for card in cards]
    inactive = {}
    if incremental:
        for key, model in models.items():
            rows = by_model[key]
            if len(rows) != model.replicas or model.ready_replicas != running.get(key, 0):
                continue
            ids = [row.id for row in rows if row.state in ('error', 'unreachable')
                   and type(getattr(row, 'id', None)) is int
                   and not getattr(row, 'deleted_at', None) and not has_subordinates(row)]
            if ids:
                inactive[key] = ids
    reservation_reason = 'not_enabled'
    if parallel:
        budgets, reservation_reason = startup_reservations(
            policy.cluster, cards, model_rows, instance_rows, inactive_ids={i for ids in inactive.values() for i in ids})
    if parallel or incremental:
        visible = {m.id: len(by_model[m.id]) for m in model_rows}
        healthy = {m.id: sum(row.state == 'running' and not getattr(row, 'deleted_at', None)
                             for row in by_model[m.id]) for m in model_rows}
        global_inflight = sum(max(model.replicas, visible[model.id]) - len(inactive.get(model.id, ())) -
                              min(model.ready_replicas, healthy[model.id]) for model in model_rows)
        cluster_inflight = sum(max(model.replicas, visible[model.id]) - len(inactive.get(model.id, ())) - running.get(model.id, 0)
                               for model in model_rows if model.cluster_id == policy.cluster)
    else:
        # Preserve the schema-v1/plugin preview contract.
        global_inflight = sum(max(0, model.replicas - model.ready_replicas) for model in model_rows)
        cluster_inflight = sum(max(0, model.replicas - running.get(model.id, 0))
                               for model in model_rows if model.cluster_id == policy.cluster)
    # Native pending replicas get first use of capacity. Parallel starts
    # require a known placement and withhold every card with unfinished work.
    waiting = ((parallel and reservation_reason != 'reserved') or
               (not parallel and any(running.get(key, 0) + len(inactive.get(key, ())) < count
                                     for key, count in current.items())))
    target = current.copy()
    # Keep all observed replicas in native accounting and in-flight guards.
    # Only participating models compete for the next startup slot.
    active = {key: rule for key, rule in rules.items() if key not in blocked}
    details = {"unsupported_placement": blocked} if blocked else {}
    if incremental:
        limit = 32 if parallel else 1
        slots = max(0, min(execution['scale_up_batch_max'],
                           min(limit, execution['max_inflight_global']) - global_inflight,
                           min(limit, execution['max_inflight_per_cluster']) - cluster_inflight))
        order, timed_out = [], False
        if active and slots and not waiting:
            target, order, timed_out = plan_startup_batch(
                active, budgets, eligible, current, slots, execution.get('solve_timeout_s', 1),
                minimum_priorities=getattr(policy, 'minimum_start_priorities', None))
        details.update(startup_order=order, startup_plan_timed_out=timed_out,
                       inactive_instance_ids=inactive)
    elif active and not waiting:
        target.update(solve(active, budgets, eligible, current,
                            execution.get("solve_timeout_s", 1), additive=True))
    preview = summarize(rules, execution, target, current, global_inflight, cluster_inflight)
    return {"revision": policy.revision, "event": event, "cluster": policy.cluster,
            "global_inflight": global_inflight, "cluster_inflight": cluster_inflight,
            "waiting_for_managed_instances": waiting,
            "parallel_safe": parallel and reservation_reason == 'reserved',
            "startup_reservation": reservation_reason, **preview, **details}


def plan_startup_batch(rules, budgets, eligible, current, slots, timeout, *, clock=monotonic,
                       minimum_priorities=None):
    """Prove a short sequence without moving any existing replicas."""
    deadline = clock() + timeout
    remaining = budgets.copy()
    counts = current.copy()
    limits = {key: rule.max_replicas for key, rule in rules.items()}
    weight = sum(rule.weight for rule in rules.values() if rule.max_replicas)
    minimum_priorities = minimum_priorities or {}
    order = []
    for _ in range(slots):
        total = sum(counts[key] for key in rules if limits[key]) + 1

        def rank(key):
            rule = rules[key]
            below_minimum = counts[key] < rule.min_replicas
            priority = minimum_priorities.get(key, rule.priority) if below_minimum else rule.priority
            return not below_minimum, priority, counts[key] * weight - total * rule.weight, key

        ranked = sorted((key for key in rules if counts[key] < limits[key]), key=rank)
        for key in ranked:
            cost = rules[key].vram_claim_bytes
            slot = None
            for card in eligible[key]:
                if clock() >= deadline:
                    return counts, order, True
                if remaining[card] >= cost and (slot is None or remaining[card] < remaining[slot]):
                    slot = card
            if slot is not None:
                remaining[slot] -= cost
                counts[key] += 1
                order.append(key)
                break
        else:
            break
    return counts, order, False


def has_subordinates(row):
    distributed = getattr(row, 'distributed_servers', None)
    # v2.3.1 includes the idle legacy orchestration fields on single-card replicas.
    return distributed is not None and (
        not isinstance(distributed, dict)
        or bool(distributed.keys() - {'mode', 'download_model_files', 'subordinate_workers',
                                      'orchestration_mode', 'workloads', 'stop_requested',
                                      'legacy_stop', 'group_recovery'})
        or distributed.get('orchestration_mode', 'legacy') != 'legacy'
        or distributed.get('stop_requested', False) is not False
        or distributed.get('workloads') is not None
        or distributed.get('legacy_stop') is not None
        or distributed.get('group_recovery') is not None
        or distributed.get('subordinate_workers') not in (None, []))


def startup_reservations(cluster, cards, models, instances, *, inactive_ids=()):
    """Reserve entire GPUs with unfinished instances; never guess a placement.

    Unassigned/absent/surplus instances or unsupported allocations defer all new
    starts in this cluster. Existing native scheduling continues unchanged.
    """
    budgets = [card.free_vram for card in cards]
    indexes = {(card.worker_id, card.index): i for i, card in enumerate(cards)}
    selected = {model.id: model for model in models if model.cluster_id == cluster}
    by_model = {key: [] for key in selected}
    for row in instances:
        if row.model_id in by_model:
            by_model[row.model_id].append(row)
    for key, model in selected.items():
        rows = by_model[key]
        if len(rows) != model.replicas:
            return budgets, 'instance_count_unsettled'
        for row in rows:
            if getattr(row, 'id', None) in inactive_ids:
                continue  # Not a startup. Native allocated VRAM is still charged.
            allocation = row.gpu_indexes
            # v2.2.3 may serialize a default object for an ordinary single-card
            # instance. The actual subordinate inventory determines distribution.
            if (getattr(row, 'deleted_at', None) or has_subordinates(row)
                    or row.state not in ('running', 'scheduled', 'initializing', 'downloading', 'starting')
                    or type(row.worker_id) is not int or not allocation
                    or any(type(index) is not int or index < 0 for index in allocation)
                    or len(set(allocation)) != len(allocation)
                    or any((row.worker_id, index) not in indexes for index in allocation)):
                return budgets, 'placement_unsettled'
            if row.state != 'running':
                for index in allocation:
                    # Allocation telemetry may lag the scheduler. Withhold the
                    # whole card rather than counting its unused bytes twice.
                    budgets[indexes[row.worker_id, index]] = 0
    return budgets, 'reserved'
