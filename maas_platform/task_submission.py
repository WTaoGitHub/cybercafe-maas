"""Control new asynchronous submissions for one catalog model in the shared task database."""
import argparse
import json

from .adapters import supports_async
from .config import Settings
from .db import Database
from .errors import ServiceError
from .model_ids import catalog_model_id


def existing_submission(c, project, model, key, request_hash, previous_default_hash=None):
    # A freeze must not hide an existing task or turn a key conflict into a retryable 503.
    old = c.execute('SELECT * FROM tasks WHERE project=%s AND idempotency_key=%s', (project, key)).fetchone()
    if old:
        if old['request_hash'] not in (request_hash, previous_default_hash):
            raise ServiceError('IDEMPOTENCY_CONFLICT', 'Key already used for different content', 409)
        return old
    if c.execute('SELECT 1 FROM task_submission_freezes WHERE model=%s', (model,)).fetchone():
        raise ServiceError('MODEL_SUBMISSIONS_CLOSED', 'New submissions are closed for this model', 503, True)
    return None


class SubmissionControl:
    def __init__(self, settings, model):
        self.settings = settings
        self.db = Database(settings.database_url)
        self.model = catalog_model_id(model)

    @staticmethod
    def _lock(c):
        # Serialize changes with final acceptance in TaskService._accept and dispatch.
        c.execute('SELECT id FROM maintenance WHERE id=1 FOR UPDATE')

    def freeze(self):
        entry = self.settings.catalog().get(self.model)
        if entry is None:
            raise ServiceError('MODEL_NOT_FOUND', 'Model capability not registered', 404)
        if not supports_async(entry['driver']):
            raise ServiceError('ASYNC_UNSUPPORTED', 'Model does not support asynchronous tasks', 422)
        with self.db.transaction() as c:
            self._lock(c)
            c.execute('INSERT INTO task_submission_freezes(model) VALUES(%s) ON CONFLICT DO NOTHING', (self.model,))

    def _require_drained(self, c):
        # Check the freeze and all task/activity states in one snapshot, even for read-only checks.
        status = c.execute("""
            SELECT EXISTS (SELECT 1 FROM task_submission_freezes WHERE model=%(model)s) AS frozen,
                   EXISTS (
                       SELECT 1 FROM tasks WHERE model=%(model)s
                           AND state IN ('QUEUED','RUNNING','RETRY_WAIT','CANCEL_REQUESTED')
                       UNION ALL
                       SELECT 1 FROM backend_activity b JOIN tasks t ON t.id=b.task_id
                           WHERE t.model=%(model)s AND b.state IN ('DISPATCHING','UNKNOWN')
                       UNION ALL
                       SELECT 1 FROM sync_activity WHERE model=%(model)s AND state IN ('DISPATCHING','UNKNOWN')
                   ) AS pending
            """, {'model': self.model}).fetchone()
        if not status['frozen']:
            raise ServiceError('MODEL_NOT_FROZEN', 'Freeze new submissions first', 409)
        if status['pending']:
            raise ServiceError('MODEL_NOT_DRAINED', 'Pending tasks or unconfirmed execution remain', 409)

    def check_drained(self):
        with self.db.transaction() as c:
            c.execute('SET TRANSACTION READ ONLY')
            self._require_drained(c)

    def unfreeze(self):
        with self.db.transaction() as c:
            self._lock(c)
            self._require_drained(c)
            c.execute('DELETE FROM task_submission_freezes WHERE model=%s', (self.model,))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('action', choices=('freeze', 'check-drained', 'unfreeze'))
    parser.add_argument('--model', required=True)
    args = parser.parse_args(argv)
    if not args.model or args.model != args.model.strip():
        parser.error('--model must be a logical model name or public alias')
    control = SubmissionControl(Settings.from_env(), args.model)
    result = {'model': control.model, 'submissions': 'frozen'}
    try:
        if args.action == 'freeze':
            control.freeze()
        elif args.action == 'check-drained':
            control.check_drained()
            result['drained'] = True
        else:
            control.unfreeze()
            result['submissions'] = 'open'
    except ServiceError as exc:
        parser.exit(1, exc.code + '\n')
    print(json.dumps(result))


if __name__ == '__main__':
    main()
