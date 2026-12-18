"""Operator ceilings for MaaS dispatch in GPUStack ready-replica mode."""
import os

from fastapi import APIRouter, Depends, Response
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from .capacity import Name
from .capacity_admission import configuration, read_budget
from .errors import ServiceError
from .model_ids import external_model_id
from .operator_auth import operator_bearer


class LimitChange(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    pool: Name | None = None
    limit: int | None = Field(ge=0)


def dispatch_limits(service, change=None):
    with service.db.transaction() as c:
        state = c.execute('SELECT * FROM maintenance WHERE id=1 FOR UPDATE').fetchone()
        caps = state['dispatch_limits']
        policy = None
        if state['record_unknown_only']:
            try:
                candidate, _, revision = configuration(service.settings)
                if candidate.uses_ready_replicas and revision == state['capacity_policy_hash']:
                    policy = candidate
            except ServiceError:
                pass  # Operators can still inspect and clear a cap during reconfiguration.

        if change is not None:
            key = change.pool or ''
            previous = caps.get(key)
            if change.limit is None:
                caps.pop(key, None)
            else:
                if policy is None:
                    raise ServiceError('READY_POLICY_REQUIRED', 'Enable the matching GPUStack ready capacity policy first', 409)
                if key and key not in policy.pools:
                    raise ServiceError('POOL_NOT_FOUND', 'Unknown capacity pool', 404)
                caps[key] = change.limit
            if previous != change.limit:
                generation = c.execute('''UPDATE maintenance SET dispatch_limits=%s, generation=generation+1,
                    updated_at=now() WHERE id=1 RETURNING generation''', (Jsonb(caps),)).fetchone()['generation']
                reason = f'pool={change.pool!r} limit={change.limit!r}'
                c.execute("""INSERT INTO maintenance_events(generation,action,reason)
                             VALUES(%s,'dispatch-limit',%s)""", (generation, reason))

        service.expire_sync(c)
        # Count authorized calls still awaiting an outcome. UNKNOWNs keep their own ledger records.
        active = c.execute("""SELECT model, count(*) AS n FROM (
            SELECT model FROM sync_activity WHERE state='DISPATCHING' UNION ALL
            SELECT t.model FROM backend_activity b JOIN tasks t ON t.id=b.task_id
            WHERE b.state='DISPATCHING') calls GROUP BY model""").fetchall()
        by_model = {r['model']: r['n'] for r in active}
        budget = read_budget(c, state['capacity_policy_hash'], policy=policy) if policy else None
        pools = {}
        for key in sorted(set(policy.pools if policy else ()) | (caps.keys() - {''})):
            pool = budget['pools'].get(key, {}) if budget else {}
            aliases = policy.pools[key].routes if policy and key in policy.pools else None
            pools[key] = {'operator_limit': caps.get(key), 'ready_replicas': pool.get('ready_replicas'),
                          'ready_slots_per_replica': pool.get('ready_slots_per_replica'),
                          'raw_total': pool.get('raw_total'),
                          'in_flight': sum(by_model.get(name, 0) for name in aliases) if aliases else None,
                          'effective_limit': pool.get('total', 0) if not state['paused'] else 0}
        effective_limit = None
        if state['record_unknown_only']:
            effective_limit = budget['global']['total'] if budget and not state['paused'] else 0
        return {'paused': state['paused'], 'ready_policy_active': policy is not None,
                'fresh_budget': budget is not None, 'operator_limit': caps.get(''),
                'effective_limit': effective_limit,
                'in_flight': sum(by_model.values()),
                'in_flight_by_model': {external_model_id(k): n for k, n in by_model.items()}, 'pools': pools}


def router(service):
    auth = operator_bearer(os.getenv('MAAS_DISPATCH_LIMIT_KEY_FILE'), 'DispatchLimitOperatorBearer')
    routes = APIRouter(prefix='/maas/ops/dispatch-limits', dependencies=[Depends(auth)])

    @routes.get('')
    def status(response: Response):
        response.headers['Cache-Control'] = 'no-store'
        return dispatch_limits(service)

    @routes.post('')
    def update(change: LimitChange, response: Response):
        response.headers['Cache-Control'] = 'no-store'
        return dispatch_limits(service, change)

    return routes
