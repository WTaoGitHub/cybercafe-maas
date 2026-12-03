"""Run the GPUStack replica regulator independently of E17 metering."""
import argparse
import asyncio
from contextlib import contextmanager, nullcontext
import fcntl
import logging
import os
from pathlib import Path
import stat
from types import SimpleNamespace
from uuid import uuid4

import httpx

from .gpu_daily_watch import KINDS, listing, run_service, watch
from .replica_contract import ControlPolicyFile
from . import replica_observe

LOG = logging.getLogger(__name__)


def writer_for_policy(policy):
    from .replica_apply import from_environment

    writer = from_environment(policy=policy)
    if writer is None:
        raise ValueError('Replica Apply authorization is missing')
    if writer.request.url != os.environ['MAAS_GPUSTACK_URL'].rstrip('/'):
        raise ValueError('Replica observations and management endpoints differ')
    return writer


@contextmanager
def writer_lock(journal):
    """Serialize Apply processes sharing this journal, including shutdown of in-flight HTTP."""
    if not journal.is_absolute() or journal.parent.is_symlink() or journal.parent.stat().st_mode & 0o077:
        raise ValueError('A private, absolute journal directory is required')
    path = journal.parent / 'regulator.lock'
    if journal == path:
        raise ValueError('The journal and regulator lock must be different files')
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, 'r+b') as handle:
        mode = os.fstat(handle.fileno()).st_mode
        if not stat.S_ISREG(mode) or mode & 0o077:
            raise ValueError('The regulator lock must be a private regular file')
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('A replica regulator already owns this journal') from None
        yield


async def subscriptions(client, signals):
    """Publish session changes from the worker and instance streams; the planner lists fresh rows."""
    while True:
        queue = asyncio.Queue(maxsize=4096)
        try:
            async with asyncio.TaskGroup() as group:
                for kind in KINDS:
                    group.create_task(watch(client, kind, queue, signals))
                connected = set()
                async with asyncio.timeout(35):
                    while len(connected) < len(KINDS):
                        kind, event = await queue.get()
                        if event is None:
                            connected.add(kind)
                signals.session = uuid4()
                signals.changed.set()
                while True:
                    await queue.get()
        except* (httpx.HTTPError, TimeoutError, ConnectionError, ValueError, asyncio.QueueFull):
            LOG.warning('Replica subscription disconnected; reconnecting')
        finally:
            signals.session = None
            signals.changed.set()
        await asyncio.sleep(2)


async def run(apply):
    policy = ControlPolicyFile(Path(os.environ['MAAS_REPLICA_OBSERVE_POLICY_PATH']),
                               allow_apply=apply, observe_only=not apply)
    key = Path(os.environ['E17_GPUSTACK_KEY_FILE']).read_text().strip()
    signals = SimpleNamespace(session=None, changed=asyncio.Event())
    async with httpx.AsyncClient(base_url=os.environ['MAAS_GPUSTACK_URL'].rstrip('/') + '/v2/',
                                 headers={'Authorization': 'Bearer ' + key},
                                 timeout=httpx.Timeout(30, connect=5)) as client:
        async with asyncio.TaskGroup() as group:
            streams = group.create_task(subscriptions(client, signals))
            try:
                await replica_observe.run(client, listing, signals, policy,
                                          writer_factory=writer_for_policy if apply else None)
            finally:
                streams.cancel()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('observe', 'apply'))
    args = parser.parse_args()
    apply = args.mode == 'apply'
    if apply and os.getenv('MAAS_REPLICA_ENABLE_APPLY') != '1':
        parser.error('Apply requires explicit runtime authorization')
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger(replica_observe.__name__).setLevel(logging.INFO)
    lock = writer_lock(Path(os.environ['MAAS_REPLICA_WRITE_JOURNAL'])) if apply else nullcontext()
    with lock:
        asyncio.run(run_service(lambda: run(apply)))


if __name__ == '__main__':
    main()
