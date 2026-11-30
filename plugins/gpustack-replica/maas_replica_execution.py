"""Replica execution guard for an injected transport.

The observe-mode Server plugin does not import or activate this module.
"""
import asyncio
from dataclasses import asdict, dataclass, field
import json
import os
from pathlib import Path
import stat
from tempfile import NamedTemporaryFile


@dataclass(frozen=True)
class Deployment:
    cluster_id: int
    owner_id: int
    binding: str  # Fingerprint of native model settings excluding replica counts.
    replicas: int
    healthy: tuple[bool, ...]  # One entry per observed, non-deleted instance.
    recovery_binding: str | None = None
    instance_ids: tuple[int, ...] = ()
    pending_unassigned_ids: tuple[int, ...] = ()
    pending_unreachable_ids: tuple[int, ...] = ()
    retained_instance_ids: tuple[int, ...] = ()

    def __post_init__(self):
        if type(self.replicas) is not int or self.replicas < 0:
            raise ValueError("Invalid native replica count")
        if any(type(value) is not bool for value in self.healthy):
            raise ValueError("Incomplete instance health snapshot")


@dataclass(frozen=True)
class Snapshot:
    revision: int
    fingerprint: str  # Capacity and state relevant to the planned action.
    deployments: dict[int, Deployment]
    complete: bool = True
    gpu_inventory: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Action:
    revision: int
    fingerprint: str
    model_id: int
    cluster_id: int
    owner_id: int
    binding: str
    before: int
    after: int
    recovery_binding: str | None = None


def inflight(deployments, cluster_id, pending=None, *, isolated_errors=None):
    """Conservatively count desired slots and visible instances once each."""
    global_count = cluster_count = 0
    for key, model in deployments.items():
        target = model.replicas
        if pending is not None and key == pending.model_id:
            target = max(target, pending.after)
        count = max(target, len(model.healthy)) - sum(model.healthy)
        isolated = (isolated_errors or {}).get(key, ())
        if isolated:
            # Caller bound the placement, state, restart policy and VRAM proof
            # to this exact native fingerprint before passing instance IDs.
            unhealthy = {i for i, ok in zip(model.instance_ids, model.healthy) if not ok}
            if (model.cluster_id != cluster_id or len(model.instance_ids) != len(model.healthy)
                    or len(model.healthy) != model.replicas or len(set(isolated)) != len(isolated)
                    or not unhealthy.issuperset(isolated)):
                raise ValueError('Stale isolated Error evidence')
            count -= len(isolated)
        global_count += count
        if model.cluster_id == cluster_id:
            cluster_count += count
    if pending is not None and pending.model_id not in deployments:
        raise ValueError("Pending write cannot be matched to a deployment")
    return global_count, cluster_count


def validate_action(snapshot, action, *, floor, batch_max, global_max, cluster_max,
                    pending_removal_proven=False, isolated_errors=None):
    if any(type(value) is not int or value < 0
           for value in (floor, batch_max, global_max, cluster_max, action.after)):
        raise ValueError("Invalid execution bounds")
    if not snapshot.complete or (snapshot.revision, snapshot.fingerprint) != (
        action.revision, action.fingerprint
    ):
        raise ValueError("Stale or incomplete execution snapshot")
    model = snapshot.deployments.get(action.model_id)
    if model is None or (model.cluster_id, model.owner_id, model.binding, model.replicas) != (
        action.cluster_id, action.owner_id, action.binding, action.before
    ):
        raise ValueError("Deployment no longer matches the action")
    delta = action.after - action.before
    if not delta or abs(delta) > batch_max:
        raise ValueError("Action exceeds the batch bounds")
    if delta > 0:
        if (isolated_errors or {}).get(action.model_id):
            raise ValueError('Startup blocked for deployment with isolated Error')
        total, local = inflight(snapshot.deployments, action.cluster_id, isolated_errors=isolated_errors)
        # Visible surplus instances may consume pressure even if the new
        # target does not increase the number of outstanding slots.
        added = max(action.after, len(model.healthy)) - max(action.before, len(model.healthy))
        if total + added > global_max or local + added > cluster_max:
            raise ValueError("In-flight startup budget exhausted")
        return
    if action.after < floor:
        raise ValueError("Target violates the automatic scale-down floor")
    healthy = sum(model.healthy)
    worst_case_removals = max(model.replicas, len(model.healthy)) - action.after
    if pending_removal_proven:
        healthy_ids = {ident for ident, ok in zip(model.instance_ids, model.healthy) if ok}
        pending_ids = set(model.pending_unassigned_ids) | set(model.pending_unreachable_ids)
        retained = set(model.retained_instance_ids)
        if retained:
            # Only unassigned Pending has a proven zero score in a mixed cohort.
            # Keep sufficient viable instances to cover the service floor.
            removable = len(model.pending_unassigned_ids) - max(0, floor - healthy)
            if worst_case_removals > removable:
                raise ValueError('Native contraction would consume recovery capacity')
        if (len(model.instance_ids) == len(model.healthy) == model.replicas
                and len(set(model.instance_ids)) == model.replicas
                and healthy_ids.isdisjoint(pending_ids)
                and retained.isdisjoint(healthy_ids | pending_ids)
                and healthy_ids | pending_ids | retained == set(model.instance_ids)
                and worst_case_removals <= len(pending_ids) and action.after >= healthy):
            return
        raise ValueError('Incomplete native Pending removal proof')
    if healthy and healthy - worst_case_removals < min(healthy, floor):
        raise ValueError("Native scale-down could remove a protected healthy instance")


class PendingWrite:
    """Private, durable record of one unresolved request for the single writer."""

    def __init__(self, path):
        self.path = Path(path)

    def _check_parent(self):
        if self.path.parent.stat().st_mode & 0o077:
            raise ValueError("Write journal directory must be private")

    def read(self):
        self._check_parent()
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return None
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
                raise ValueError("Write journal must be a private regular file")
            return Action(**json.loads(handle.read(65537)))

    def _sync_parent(self):
        fd = os.open(self.path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def reserve(self, action):
        self._check_parent()
        with NamedTemporaryFile(mode="w", dir=self.path.parent) as handle:
            json.dump(asdict(action), handle)
            handle.flush()
            os.fsync(handle.fileno())
            os.link(handle.name, self.path)  # Fail if an unresolved request already exists.
            self._sync_parent()

    def clear(self):
        self.path.unlink()
        self._sync_parent()


class WriteNotSent(Exception):
    """The final local gate rejected the request before transport dispatch."""


class Executor:
    """Run a bounded write through an injected adapter and confirm by readback."""

    def __init__(self, journal, read, write, *, write_timeout=2, read_timeout=5, on_confirm=None):
        self.journal, self.read, self.write = journal, read, write
        self.write_timeout = write_timeout
        self.read_timeout = read_timeout
        self.lock = asyncio.Lock()
        self.on_confirm = on_confirm

    async def _recover(self):
        pending = self.journal.read()
        if pending is None:
            return "idle"
        try:
            snapshot = await asyncio.wait_for(self.read(), timeout=self.read_timeout)
        except (OSError, TimeoutError):
            return "unresolved"
        if not snapshot.complete:
            return "unresolved"
        model = snapshot.deployments.get(pending.model_id)
        if model is None or (model.cluster_id, model.owner_id) != (pending.cluster_id, pending.owner_id):
            return "conflict"
        if model.binding != pending.binding and (
            pending.recovery_binding is None or model.recovery_binding != pending.recovery_binding
        ):
            return "conflict"
        if model.replicas == pending.after:
            if pending.after < pending.before and len(model.healthy) > pending.after:
                return "converging"
            if self.on_confirm is not None:
                try:
                    await asyncio.wait_for(self.on_confirm(pending), timeout=self.read_timeout)
                except (OSError, TimeoutError, ValueError, KeyError):
                    return "confirmation_unresolved"
            self.journal.clear()
            return "confirmed"
        # The old value is not proof that a timed-out request did not commit.
        return "unresolved" if model.replicas == pending.before else "conflict"

    async def recover(self):
        async with self.lock:
            return await self._recover()

    async def submit(self, action, *, floor, batch_max, global_max, cluster_max,
                     pending_removal_proven=False, isolated_errors=None):
        async with self.lock:
            if self.journal.read() is not None:
                return "unresolved"
            snapshot = await asyncio.wait_for(self.read(), timeout=self.read_timeout)
            validate_action(snapshot, action, floor=floor, batch_max=batch_max,
                            global_max=global_max, cluster_max=cluster_max,
                            pending_removal_proven=pending_removal_proven, isolated_errors=isolated_errors)
            self.journal.reserve(action)
            try:
                await asyncio.wait_for(self.write(action), timeout=self.write_timeout)
            except WriteNotSent as error:
                self.journal.clear()
                return str(error)
            except (OSError, TimeoutError):
                return "unresolved"
            return await self._recover()
