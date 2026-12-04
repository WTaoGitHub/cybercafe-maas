from pathlib import Path
import hashlib, os, shutil, uuid, fcntl
from functools import wraps
from contextlib import contextmanager


@contextmanager
def lifecycle_lock(store, *, blocking=True):
    """The same cross-process lock for writers and final GC rechecks."""
    with (store.root / '.lifecycle.lock').open('a+b') as lock:
        os.chmod(lock.fileno(),0o600)
        try:
            fcntl.flock(lock,fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
            return
        yield True


def serialized_artifacts(method):
    """One shared POSIX volume: hold across file writes AND metadata commit.

    All API/executor/GC processes must mount the same artifact root. The lock
    file is never removed. A process death releases flock automatically.
    """
    @wraps(method)
    def locked(self,*args,**kwargs):
        with lifecycle_lock(self.store):
            return method(self,*args,**kwargs)
    return locked

from .errors import ServiceError


class ArtifactStore:
    def __init__(self, settings):
        self.root = Path(settings.artifact_root)
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.min_free_bytes = settings.min_free_bytes

    def ensure_space(self, size=0):
        if shutil.disk_usage(self.root).free < self.min_free_bytes + size:
            raise ServiceError('STORAGE_FULL', 'Insufficient artifact storage', 503, True)

    def path(self, ident):
        if not ident.startswith('art_') or len(ident) != 36 or any(c not in '0123456789abcdef' for c in ident[4:]):
            raise ServiceError('NOT_FOUND', 'Artifact not found', 404)
        return self.root / ident

    @contextmanager
    def stage(self):
        temp = self.root / ('.art_' + uuid.uuid4().hex)
        with open(temp, 'xb', opener=lambda path, flags: os.open(path, flags, 0o600)) as file:
            try:
                # GC may scan during network reads, before the publication lock is acquired.
                fcntl.flock(file, fcntl.LOCK_EX)
                yield temp, file
            finally:
                temp.unlink(missing_ok=True)

    def publish(self, temp, file, digest):
        ident = temp.name[1:]
        file.flush()
        os.fsync(file.fileno())
        os.replace(temp, self.path(ident))
        fd = os.open(self.root, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        return {'id': ident, 'size': file.tell(), 'sha256': digest}

    def put(self, data):
        self.ensure_space(len(data))
        with self.stage() as (temp, file):
            file.write(data)
            return self.publish(temp, file, hashlib.sha256(data).hexdigest())

    def remove(self, ident):
        self.path(ident).unlink(missing_ok=True)
