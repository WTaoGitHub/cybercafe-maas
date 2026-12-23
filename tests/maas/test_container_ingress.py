import json
from pathlib import Path
import re
from unittest.mock import Mock

import pytest

from maas_platform.container_ingress import render_private_consumer_nginx
from scripts.maas.runtime import sync_consumer_private


def test_private_consumer_edge_preserves_business_contract():
    template = (Path(__file__).resolve().parents[2] / 'deploy/maas/edge.nginx.conf').read_text()
    output = render_private_consumer_nginx(template, '10.20.30.40')
    for retained in ('/maas/v1/ocr 1;', 'proxy_set_header Authorization $http_authorization;',
                     'proxy_next_upstream off;', 'if ($maas_path = 0)', 'client_max_body_size 20m;',
                     'proxy_set_header X-Project "";', 'proxy_pass http://127.0.0.1:18830;'):
        assert retained in output
    assert output.replace('listen 10.20.30.40:18831;',
                          'listen 127.0.0.1:18831;\n        listen [::1]:18831;') == template
    with pytest.raises(ValueError, match='loopback'):
        render_private_consumer_nginx(template.replace('127.0.0.1:18831', '0.0.0.0:18831'), '10.20.30.40')
    with pytest.raises(ValueError, match='loopback'):
        render_private_consumer_nginx(template.replace('server_name _;', 'listen 0.0.0.0:18831;'), '10.20.30.40')


def test_private_consumer_policy_tracks_only_local_business_bridges(monkeypatch):
    # Simulate Docker and kernel inventory without touching the host network.
    business = dict(Name='business', Driver='bridge', Scope='local', Internal=False,
                    Id='abcdef0123456789', Options={})
    networks = [
        business,
        dict(business, Name='maas-backend', Id='111111111111'),
        dict(business, Name='internal', Id='222222222222', Internal=True),
        dict(business, Name='deleted', Id='333333333333'),
        dict(business, Name='bridge', Id='444444444444',
             Options={'com.docker.network.bridge.name': 'docker0'}),
    ]
    links = ['docker0', 'br-abcdef012345', 'br-111111111111', 'br-222222222222']

    def run(*args):
        if args[:3] == ('docker', 'network', 'ls'):
            return '\n'.join(row['Id'] for row in networks)
        if args[:3] == ('docker', 'network', 'inspect'):
            return json.dumps(networks)
        assert args == ('ip', '-j', 'link', 'show', 'type', 'bridge')
        return json.dumps([{'ifname': name} for name in links])

    monkeypatch.setattr(sync_consumer_private, 'run', run)
    assert sync_consumer_private.business_interfaces() == ['br-abcdef012345', 'docker0']
    business['Id'] = '555555555555'
    links.append('br-555555555555')
    assert sync_consumer_private.business_interfaces() == ['br-555555555555', 'docker0']


@pytest.mark.parametrize('interfaces', [[], ['br-abcdef012345']])
def test_private_consumer_policy_blocks_other_sources_even_without_bridges(monkeypatch, interfaces):
    run = Mock()
    monkeypatch.setattr(sync_consumer_private, 'run', run)
    sync_consumer_private.apply('10.20.30.40', interfaces)
    run.assert_called_once()
    assert run.call_args.args == ('nft', '-f', '-')
    rules = [line for line in run.call_args.kwargs['input'].splitlines() if line.startswith('add rule ')]
    prefix = 'add rule inet maas_consumer_private input ip daddr 10.20.30.40 tcp dport 18831 '
    allows = [prefix + 'iifname { "br-abcdef012345" } return'] if interfaces else []
    assert rules == allows + [prefix + 'counter drop']


def test_private_consumer_edge_binds_only_configured_private_address():
    template = (Path(__file__).resolve().parents[2] / 'deploy/maas/edge.nginx.conf').read_text()
    output = render_private_consumer_nginx(template, '10.20.30.40')
    assert [line.strip() for line in output.splitlines() if line.strip().startswith('listen ')] == [
        'listen 10.20.30.40:18831;'
    ]
    assert 'proxy_pass http://127.0.0.1:18830;' in output
    for address in ('0.0.0.0', '127.0.0.1', '192.0.2.10'):
        with pytest.raises(ValueError):
            render_private_consumer_nginx(template, address)


def test_private_consumer_edge_streams_artifact_uploads_with_exact_byte_limit():
    from maas_platform.documents import MAX_PDF_BYTES

    template = (Path(__file__).resolve().parents[2] / 'deploy/maas/edge.nginx.conf').read_text()
    output = render_private_consumer_nginx(template, '10.20.30.40')
    location = output.split('location = /maas/v1/artifacts {', 1)[1].split('location / {', 1)[0]
    assert f'client_max_body_size {MAX_PDF_BYTES};' in location
    assert 'proxy_request_buffering off;' in location
    assert 'proxy_http_version 1.1;' in location
    assert 'proxy_next_upstream off;' in location
    assert 'proxy_set_header Authorization $http_authorization;' in location
    assert 'client_max_body_size 20m;' in output


@pytest.mark.parametrize('suffix,allowed', [
    ('tasks/task_example?', True),
    ('tasks/task_example?usage_type=tokens', True),
    ('tasks/task_example?include_result=false', True),
    ('tasks/task_example?include_result=true', True),
    ('tasks/task_example?usage_type=tokens&include_result=false', True),
    ('tasks/task_example?include_result=false&usage_type=tokens', True),
    ('tasks/task_example?include_result=invalid', True),
    ('tasks/task_example?include_result=false&include_result=true', False),
    ('tasks/task_example?usage_type=images&usage_type=tokens', False),
    ('tasks/task_example?include_result=false&other=value', False),
    ('tasks/task_example?include_result=false;usage_type=tokens', False),
    ('tasks/task_example/usage?usage_type=tokens', False),
    ('usages/usage_example?usage_type=tokens', False),
    ('usages/usage_example?', True),
    ('tasks/task_example/usage?', True),
    ('usages?', True),
    ('usages?start_time=2026-12-08T00:00:00Z&end_time=2026-12-09T00:00:00Z&source_type=sync&model=PP-OCRv4&limit=50&cursor=eyJjIjoiIn0', True),
    ('usages?usage_type=tokens', False),
    ('usages?limit=10;source_type=sync', False),
    ('usage-requests/a..B-1_2?', True),
    ('usage-requests/X?limit=1&cursor=xyz%2Fabc', True),
    ('usage-requests/X?cursor=xyz&limit=10', True),
    ('usage-requests/X?source_type=sync', False),
    ('usage-requests/X?limit=1;cursor=xyz', False),
    ('tasks/task_example/usage?include_result=false', False),
    ('tasks/task_example/cancel?include_result=false', False),
    ('artifacts/art_example?include_result=false', False),
    ('models/PP-OCRv4?', True),
    ('models/PP-OCRv4?with_meta=true', False),
])
def test_task_query_allowlist(suffix, allowed):
    template = (Path(__file__).resolve().parents[2] / 'deploy/maas/edge.nginx.conf').read_text()
    query_map = template.split('map "$uri?$args" $maas_query_allowed {', 1)[1].split('}', 1)[0]
    regexes = re.findall(r'^\s*(?:"~([^"]+)"|~(\S+))\s+1;', query_map, re.M)
    assert any(re.search(quoted or bare, '/maas/v1/' + suffix) for quoted, bare in regexes) is allowed


@pytest.mark.parametrize('path,allowed', [
    ('/maas/v1/usages', True),
    ('/maas/v1/usages/usage_example', True),
    ('/maas/v1/tasks/task_example/usage', True),
    ('/maas/v1/usage/usage_example', False),
])
def test_usage_path_allowlist(path, allowed):
    template = (Path(__file__).resolve().parents[2] / 'deploy/maas/edge.nginx.conf').read_text()
    path_map = template.split('map $uri $maas_path {', 1)[1].split('\n    }', 1)[0]
    rules = re.findall(r'^\s*(\S+) 1;', path_map, re.M)
    assert any((re.search(rule[1:], path) if rule.startswith('~') else rule == path) for rule in rules) is allowed


@pytest.mark.parametrize('name', ['edge.nginx.conf', 'edge.nginx.conf.example'])
def test_usage_request_headers_also_cover_early_edge_errors(name):
    template = (Path(__file__).resolve().parents[2] / 'deploy/maas' / name).read_text()
    if name == 'edge.nginx.conf':
        template = render_private_consumer_nginx(template, '10.20.30.40')
    before, query = template.split('location ~ ^/maas/v1/usage-requests/ {')
    assert 'access_log off;' in before
    assert 'add_header Cache-Control $usage_cache_control always;' in before
    assert 'proxy_hide_header Cache-Control;' in query.split('location ', 1)[0]
    assert template.count('proxy_hide_header Cache-Control;') == 1


@pytest.mark.parametrize('name',['edge.nginx.conf','edge.nginx.conf.example'])
def test_shutdown_post_has_exact_path_small_body_and_no_upstream_retry(name):
    template=(Path(__file__).resolve().parents[2]/'deploy/maas'/name).read_text()
    location=template.split('location = /maas/internal/worker-shutdown-events {',1)[1].split('proxy_set_header Authorization $http_authorization;',1)[0]
    assert 'limit_except POST { deny all; }' in location
    assert 'client_max_body_size 4k;' in location
    assert 'proxy_next_upstream off;' in location
    assert 'proxy_pass http://127.0.0.1:18830;' in location


@pytest.mark.parametrize('name', ['edge.nginx.conf', 'edge.nginx.conf.example'])
def test_only_generation_endpoints_get_longer_read_timeout(name):
    conf = (Path(__file__).resolve().parents[2] / 'deploy/maas' / name).read_text()
    marker = 'location ~ ^/maas/v1/(chat/completions|responses)$ {'
    before, after = conf.split(marker)
    generation, other = re.split(r'\n\s*}', after, maxsplit=1)
    assert 'proxy_read_timeout 330s;' in generation and 'proxy_next_upstream off;' in generation
    assert '330s' not in before + other and 'proxy_read_timeout 125s;' in before + other
