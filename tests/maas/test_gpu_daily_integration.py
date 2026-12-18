from datetime import date
from uuid import uuid4

from test_integration import env
from maas_platform import gpu_daily
from maas_platform.gpu_daily_watch import cards_for, persist, seal_pending
from maas_platform.model_ids import PUBLIC_MODEL_IDS
from maas_platform.responses_connector import TEXT_MODEL, VISION_CHAT_MODEL


def test_daily_report_displays_external_ids_without_changing_sealed_or_deployment_names(env):
    client, service, *_ = env
    day = date(2026, 11, 5)
    start, _ = gpu_daily.bounds(day)
    session = uuid4()
    rows = [{'logical_model_name': name, 'gpustack_deployment_id': str(i),
             'gpustack_deployment_name': name or 'no-mapping'}
            for i, name in enumerate((TEXT_MODEL, VISION_CHAT_MODEL, None), 1)]
    persist(service.db, start, session, {'GPU-a': rows})
    persist(service.db, start + 30, session, {})
    gpu_daily.seal(service.db, day)
    path = f'/maas/v1/gpu-daily-reports/{day}'
    response = client.get(path).json()
    assert response['records'][0]['models'] == [
        {**row, 'logical_model_name': PUBLIC_MODEL_IDS[row['logical_model_name']]} for row in rows[:2]
    ] + [rows[2]]
    assert client.get(path).json() == response
    with service.db.transaction() as conn:
        original = conn.execute('SELECT payload FROM e17.daily_reports WHERE day=%s', (day,)).fetchone()
        assert original['payload']['records'][0]['models'] == rows


def test_sealed_daily_report_is_queryable_without_credentials(env):
    from fastapi.testclient import TestClient
    from maas_platform.api import create_app

    _, service, settings, auth, _ = env
    day = date(2026, 11, 5)
    start, _ = gpu_daily.bounds(day)
    model = {'logical_model_name': 'ocr.default', 'gpustack_deployment_id': '18',
             'gpustack_deployment_name': 'ocr-native'}
    worker = {'id': 1, 'state': 'ready', 'status': {'gpu_devices': [{'index': 0, 'uuid': 'GPU-a'}]}}
    replica = {'state': 'running', 'worker_id': 1, 'gpu_indexes': [0],
               'model_id': 18, 'model_name': 'ocr-native'}
    cards = cards_for({1: worker}, {1: replica, 2: replica}, {'ocr-native': ['ocr.default']})
    assert cards == {'GPU-a': [model]}
    session = uuid4()
    persist(service.db, start - 15, session, cards)
    persist(service.db, start + 15, session, {})
    persist(service.db, start + 45, session, {})
    seal_pending(service.db, day)
    path = '/maas/v1/gpu-daily-reports/2026-11-05'
    with TestClient(create_app(settings, auth)) as client:
        response = client.get(path)
        missing = client.get('/maas/v1/gpu-daily-reports/2026-11-06')
        assert missing.status_code == 404
        assert missing.json()['detail']['code'] == 'GPU_DAILY_REPORT_UNAVAILABLE'
        assert response.status_code == 200
        payload = response.json()
    assert payload['coverage'] == {'covered_seconds': 45, 'total_seconds': 86400, 'percent': 0.05}
    assert payload['records'] == [{
        'gpu_uuid': 'GPU-a', 'online_from': '2026-11-05T00:00:00+08:00',
        'online_until': '2026-11-05T00:00:15+08:00', 'models': [model],
    }]
    with service.db.transaction() as conn:
        previous = conn.execute('SELECT payload FROM e17.daily_reports WHERE day < %s', (day,)).fetchone()
        assert previous['payload']['records'][0]['online_until'] == payload['records'][0]['online_from']
    seal_pending(service.db, day)
    with service.db.transaction() as conn:
        assert conn.execute('SELECT payload FROM e17.daily_reports WHERE day=%s', (day,)).fetchone()['payload'] == payload


def test_coverage_includes_offline_observation_and_excludes_session_gap():
    day = date(2026, 11, 5)
    start, end = gpu_daily.bounds(day)
    payload = gpu_daily.build(day, [
        (start - 30, 'first', {}), (start + 30, 'first', {}),
        (start + 60, 'second', {}), (start + 90, 'second', {}),
        (end - 30, 'second', {}), (end + 30, 'second', {}),
    ])
    assert payload['records'] == []
    assert payload['coverage'] == {'covered_seconds': 90, 'total_seconds': 86400, 'percent': 0.1}
