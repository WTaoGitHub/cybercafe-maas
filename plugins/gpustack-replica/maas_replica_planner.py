"""Replica planning shared by the GPUStack plugin and MaaS."""
from dataclasses import dataclass
from collections import defaultdict
import re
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
    worker_name: str | None = None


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
                tuple(sorted((worker.labels or {}).items())), device.type, getattr(worker, 'name', None))
    return {ident: None if ident in unknown else devices for ident, devices in clusters.items()}


def plan_snapshot(policy, event, devices, model_rows, instance_rows):
    if event not in ARRIVAL_EVENTS:
        raise ValueError("Phase one requires a confirmed GPU arrival")
    return plan_capacity(policy, devices, model_rows, instance_rows, event=event)


def eligible_cards(cards, model):
    """None means unsupported placement. An empty list means no matching Ready card."""
    if (model.cpu_offloading or model.distributed_inference_across_workers
            or getattr(model, "gpu_type_selector", None)
            or (model.worker_selector is not None and not isinstance(model.worker_selector, dict))):
        return None
    selector = model.gpu_selector
    allowed = None
    if selector is not None:
        if not isinstance(selector, dict) or selector.keys() - {'gpu_ids', 'gpus_per_replica'}:
            return None
        ids = selector.get('gpu_ids')
        count = selector.get('gpus_per_replica')
        if (not isinstance(ids, list) or not ids
                or not all(isinstance(i, str) and re.fullmatch(r'.+:cuda:(0|[1-9][0-9]*)', i) for i in ids)
                or (count is None and len(ids) != 1)
                or (count is not None and (type(count) is not int or count != 1))):
            return None
        allowed = set(ids)
        names = {}
        for card in cards:
            if card.kind != 'cuda':
                continue
            if (not isinstance(card.worker_name, str) or not card.worker_name
                    or names.setdefault(card.worker_name, card.worker_id) != card.worker_id):
                return None
    labels = model.worker_selector or {}
    return [i for i, card in enumerate(cards) if card.kind == 'cuda'
            and (allowed is None or f'{card.worker_name}:cuda:{card.index}' in allowed)
            and all(dict(card.labels).get(k) == v for k, v in labels.items())]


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
    eligible = {}
    blocked = []
    for key, model in models.items():
        matches = eligible_cards(cards, model)
        if (str((model.env or {}).get("GPUSTACK_MODEL_VRAM_CLAIM")) != str(rules[key].vram_claim_bytes)
                or (getattr(policy, 'schema_version', 1) != 2 and (model.gpu_selector or matches is None))):
            raise ValueError("Unsupported placement or GPU claim mismatch")
        if matches is None:
            blocked.append(key)
        eligible[key] = matches or []
    by_model = defaultdict(list)
    running = {}
    for instance in instance_rows:
        by_model[instance.model_id].append(instance)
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
    details = {}
    if incremental:
        limit = 32 if parallel else 1
        slots = max(0, min(execution['scale_up_batch_max'],
                           min(limit, execution['max_inflight_global']) - global_inflight,
                           min(limit, execution['max_inflight_per_cluster']) - cluster_inflight))
        order, timed_out = [], False
        if slots and not waiting:
            target, order, timed_out = plan_startup_batch(
                rules, budgets, eligible, current, slots, execution.get('solve_timeout_s', 1),
                minimum_priorities=getattr(policy, 'minimum_start_priorities', None))
        details = {'startup_order': order, 'startup_plan_timed_out': timed_out,
                   'inactive_instance_ids': inactive}
    elif not waiting:
        target = solve(rules, budgets, eligible, current,
                       execution.get("solve_timeout_s", 1), additive=True)
    preview = summarize(rules, execution, target, current, global_inflight, cluster_inflight)
    if blocked:
        details['unsupported_placement'] = blocked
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
    return distributed is not None and (
        not isinstance(distributed, dict)
        or bool(distributed.keys() - {'mode', 'download_model_files', 'subordinate_workers'})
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
