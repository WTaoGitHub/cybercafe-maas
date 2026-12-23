"""Hardware labels for authenticated diskless worker status reports."""

import re


# Keep Ti and SUPER distinct. Unknown device families must not match a desktop RTX.
RTX = re.compile(
    r"(?:nvidia )?(?:geforce )?(?:rtx[- ]?)?([1-9][0-9]{3})(?:[ -]?(ti))?(?:[ -]?(super))?"
)
GIB = 1 << 30


def update_gpu_labels(worker, status):
    """Called only after the handoff guard has verified the active session."""
    if worker.cluster_id != 2 or not worker.external_id or not status:
        return
    devices = status.gpu_devices
    if not devices or len(devices) != 1:
        return
    gpu = devices[0]
    if not gpu.uuid or gpu.uuid.lower() != worker.external_id.lower():
        return
    vendor = (gpu.vendor or "").strip().lower()
    model = RTX.fullmatch(" ".join((gpu.name or "").lower().split()))
    total = gpu.memory.total if gpu.memory else None
    if vendor != "nvidia" or not model or not total or total <= 0:
        return

    # GPUStack reports bytes. Driver reservations can leave a 12 GiB card just under 12.
    gib = (total + GIB // 2) // GIB
    if gib == 0:
        return
    hardware = {
        "gpu-vendor": vendor,
        "gpu-model": "-".join(part for part in model.groups() if part),
        "gpu-memory": f"{gib}g",
    }
    labels = worker.labels or {}
    if any(labels.get(key) != value for key, value in hardware.items()):
        # Assign a new dict so SQLAlchemy detects the change to the JSON column.
        worker.labels = {**labels, **hardware}
