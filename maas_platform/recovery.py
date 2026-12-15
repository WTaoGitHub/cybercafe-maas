"""Private real-inference recovery probes; never exposed as a customer route."""
import asyncio,base64,json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import threading
import time
from types import SimpleNamespace
from .capacity_admission import configuration, read_budget
from .chat_connector import CHAT_DRIVER
from .responses_connector import RESPONSES_DRIVER
from .errors import ServiceError
from .ocr_connector import OCRResult
from .sync_ingress import SyncIngress


def probe_async_ocr(service, ingress, who, name, model, data, media):
    from .adapters import adapter_for, ExecutionContext
    service.auth.authorize(who, name, model)
    state = {'token': None, 'confirmed': False}
    def begin(task, *, validate_route=None):
        token, route = ingress.begin_dispatch(who, name, model['max_runtime_s'], probe=True,
                                              expected_model=model, validate_route=validate_route)
        task['token'] = state['token'] = token
        return route
    def complete(_):
        state['confirmed'] = True
    proxy = SimpleNamespace(settings=service.settings, auth=service.auth, db=service.db,
        cancelled=lambda _: False, read_task_input=lambda _: (data, media),
        begin_backend=begin, complete_backend=complete)
    document = model['driver'] == 'gpustack.document_ocr'
    task = {'parameters': {'dpi': 150} if document else {},
            'deadline': datetime.now(timezone.utc) + timedelta(seconds=model['max_runtime_s'])}
    ctx = ExecutionContext(task, proxy, threading.Event(), time.monotonic() + model['max_runtime_s'], model, who,
                           attempt_kind='sync')
    successful = False
    try:
        output = adapter_for(model['driver']).execute(ctx)
        successful = True
        state['confirmed'] = True
        facts = {'pages': output['page_count']} if document else {'text_chars': len(output['text'])}
        return {'model': name, 'revision': model['revision'], **facts}
    finally:
        if state['token'] is not None:
            ingress.finish(state['token'], state['confirmed'], successful)


def probe_models(service):
    settings = service.settings
    models = {name: model for name, model in settings.catalog().items() if model.get('upstream_model')}
    if not models or not settings.capacity_policy_file:
        return models
    policy, aliases, revision = configuration(settings)
    if not policy.uses_ready_replicas:
        return models
    with service.db.transaction() as c:
        active = c.execute('SELECT capacity_policy_hash FROM maintenance WHERE id=1').fetchone()
        budget = read_budget(c, revision) if active['capacity_policy_hash'] == revision else None
    if not budget or budget.get('source') != 'gpustack_ready':
        return models
    stopped = {key for key, pool in budget['pools'].items() if pool.get('explicitly_stopped') is True}
    return {name: model for name, model in models.items() if aliases.get(name) not in stopped}


def probe_registered_models(service,credential_id,image_path):
    models = probe_models(service)
    if not models:return []
    image_probe = any(model['driver'] not in (CHAT_DRIVER, RESPONSES_DRIVER) for model in models.values())
    if not credential_id or (image_probe and not image_path):
        raise ValueError('Recovery requires --credential-id and --probe-image for network models')
    binding=next((r for r in service.auth.bindings() if r['id']==credential_id),None)
    if not binding:raise ValueError('Recovery credential is not registered')
    who=service.auth.for_task(binding['id'],binding['project'])
    if image_probe:
        with Path(image_path).open('rb') as f:data=f.read(service.settings.max_input_bytes+1)
        media='image/png' if data.startswith(b'\x89PNG\r\n\x1a\n') else ('image/jpeg' if data.startswith(b'\xff\xd8\xff') else None)
        if not media or len(data)>service.settings.max_input_bytes:raise ValueError('Probe must be a bounded PNG/JPEG file')
    outputs=[];ingress=SyncIngress(service)
    for name,model in models.items():
        if model['driver'] == RESPONSES_DRIVER:
            body = {'model': name, 'input': 'Reply with OK.', 'max_output_tokens': 16, 'temperature': 0}
            response = asyncio.run(ingress.infer(who, body, probe=True, responses=True))
            result = json.loads(response.body)
            content = ''.join(part['text'] for item in result['output'] if item['type'] == 'message'
                              for part in item['content'] if part['type'] == 'output_text')
            if result['status'] != 'completed' or not content.strip():
                raise ServiceError('RECOVERY_OUTPUT', 'Recovery response contains no answer', 502)
            outputs.append({'model': name, 'revision': model['revision'], 'text_chars': len(content)})
            continue
        if model['driver'] == CHAT_DRIVER:
            body = {'model': name, 'messages': [{'role': 'user', 'content': 'Reply with OK.'}],
                    'max_tokens': 8, 'temperature': 0}
            response = asyncio.run(ingress.infer(who, body, probe=True))
            content = json.loads(response.body)['choices'][0]['message'].get('content')
            if not content or not content.strip():
                raise ServiceError('RECOVERY_OUTPUT', 'Recovery response contains no answer', 502)
            outputs.append({'model': name, 'revision': model['revision'], 'text_chars': len(content)})
            continue
        if model['driver'] in ('gpustack.document_ocr', 'gpustack.ovisocr3'):
            outputs.append(probe_async_ocr(service,ingress,who,name,model,data,media))
            continue
        if model['driver']!='gpustack.ocr':
            raise ServiceError('RECOVERY_UNSUPPORTED','Register a recovery probe for each network connector',409)
        body={'model':name,'stream':False,'messages':[{'role':'user','content':[{'type':'image_url','image_url':{'url':'data:'+media+';base64,'+base64.b64encode(data).decode()}}]}]}
        response=asyncio.run(ingress.infer(who,body,probe=True))
        try:
            result=OCRResult.model_validate(json.loads(json.loads(response.body)['choices'][0]['message']['content']))
        except (ValueError,KeyError,IndexError,TypeError):
            raise ServiceError('RECOVERY_OUTPUT','Recovery response is not valid OCR output',502) from None
        outputs.append({'model':name,'revision':model['revision'],'lines':len(result.lines)})
    return outputs
