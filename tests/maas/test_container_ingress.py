from pathlib import Path
import re
import pytest
from maas_platform.container_ingress import (
    container_http_clients, render_nginx, render_private_consumer_nginx,
)
from maas_platform.boundary_policy import rules

BASE = {'node':'XZ-31-001','interface':'enp3s0','bridge_subnets':['172.17.0.0/16']}
CLIENT = {'interface':'br-bac8bba30f24','source_cidr':'172.18.0.0/16',
          'listen_address':'172.18.0.1','port':18831}


def test_exception_is_scoped_to_bridge_source_destination_and_business_port():
    cfg={**BASE,'container_http_clients':[CLIENT]}
    extra=set(rules(cfg,4))-set(rules(BASE,4))
    assert extra=={'-A MAAS-P4-EARLY -i br-bac8bba30f24 -s 172.18.0.0/16 -d 172.18.0.1/32 -p tcp --dport 18831 -j RETURN'}
    assert rules(cfg,6)==rules(BASE,6)
    rows=rules(cfg,4)
    assert rows.index(next(iter(extra))) < next(i for i,r in enumerate(rows) if '--dst-type LOCAL' in r)


@pytest.mark.parametrize('patch',[
    {'source_cidr':'0.0.0.0/0'}, {'source_cidr':'8.8.8.0/24','listen_address':'8.8.8.1'},
    {'listen_address':'0.0.0.0'}, {'listen_address':'10.11.31.1'},
    {'listen_address':'172.18.255.255'}, {'listen_address':'172.18.0.0'},
    {'interface':'enp3s0'}, {'interface':'br-x;evil'}, {'port':18830},
])
def test_widened_or_malformed_policy_is_rejected(patch):
    with pytest.raises(ValueError):
        container_http_clients({**BASE,'container_http_clients':[{**CLIENT,**patch}]})


def test_non_controller_and_duplicate_addresses_rejected():
    for cfg in ({**BASE,'node':'XZ-31-002','container_http_clients':[CLIENT]},
                {**BASE,'container_http_clients':[CLIENT,CLIENT]}):
        with pytest.raises(ValueError):container_http_clients(cfg)


def test_new_process_only_binds_gateway_and_retains_business_contract():
    template=(Path(__file__).resolve().parents[2]/'deploy/maas/edge.nginx.conf').read_text()
    output=render_nginx(template,{**BASE,'container_http_clients':[CLIENT]})
    assert 'listen 172.18.0.1:18831;' in output
    assert 'listen 127.0.0.1' not in output and 'listen [::1]' not in output
    assert 'allow 172.18.0.0/16;\n        deny all;' in output
    for retained in ('/ocr 1;', '/maas/v1/ocr 1;', 'proxy_set_header Authorization $http_authorization;',
                     'proxy_next_upstream off;', 'if ($maas_path = 0)', 'client_max_body_size 20m;',
                     'proxy_set_header X-Project "";', 'proxy_pass http://127.0.0.1:18830;'):
        assert retained in output
    assert 'listen 127.0.0.1:18831;' in template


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
    ('tasks/task_example/usage?include_result=false', False),
    ('tasks/task_example/cancel?include_result=false', False),
    ('artifacts/art_example?include_result=false', False),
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
    path_map = template.split('map $uri $maas_path {', 1)[1].split('}', 1)[0]
    rules = re.findall(r'^\s*(\S+) 1;', path_map, re.M)
    assert any((re.search(rule[1:], path) if rule.startswith('~') else rule == path) for rule in rules) is allowed


@pytest.mark.parametrize('name',['edge.nginx.conf','edge.nginx.conf.example'])
def test_shutdown_post_has_exact_path_small_body_and_no_upstream_retry(name):
    template=(Path(__file__).resolve().parents[2]/'deploy/maas'/name).read_text()
    location=template.split('location = /maas/internal/worker-shutdown-events {',1)[1].split('proxy_set_header Authorization $http_authorization;',1)[0]
    assert 'limit_except POST { deny all; }' in location
    assert 'client_max_body_size 4k;' in location
    assert 'proxy_next_upstream off;' in location
    assert 'proxy_pass http://127.0.0.1:18830;' in location
