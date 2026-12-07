"""Describe the document model on the existing task, artifact and usage routes."""
import copy
from maas_platform.document_ocr import DocumentInput, DocumentParameters, DocumentOCRAdapter
from maas_platform.documents import MAX_PDF_BYTES


def merge_document(doc):
    schemas, paths = doc['components']['schemas'], doc['paths']
    pdf_upload_limit = f'{MAX_PDF_BYTES // 1024**2} MiB（{MAX_PDF_BYTES:,} 字节）'
    ref = lambda name: {'$ref': '#/components/schemas/'+name}
    for model in (DocumentInput, DocumentParameters):
        schema = model.model_json_schema(ref_template='#/components/schemas/{model}')
        schema.pop('$defs', None)  # ImageReference is already exported by the image model.
        schemas[model.__name__] = schema
    schemas['TaskCreate']['properties']['input'] = {'oneOf': [ref('OCRInput'), ref('DocumentInput')]}
    schemas['TaskCreate']['properties']['parameters'] = {
        'anyOf': [ref('OCRParameters'), ref('DocumentParameters')], 'default': {},
        'description': '按model校验。PDF的dpi仅允许150或200，默认150；单图沿用原始像素。'}
    schemas['TaskCreate']['properties']['model']['description'] = '已授权逻辑模型名：ocr.default 或受控试点 document.unlimited-ocr-2。'
    schemas['TaskCreate']['properties']['max_attempts']['description'] += ' 文档任务默认2，范围1–3，包含首次尝试。'
    schemas['TaskCreate']['properties']['timeout_seconds']['description'] += ' 文档省略时900秒，显式值不得超过900秒。'
    document_usage = copy.deepcopy(schemas['OCRUsage'])
    document_usage.pop('examples', None)
    document_usage['required'].remove('successful_images')
    document_usage['required'].append('successful_pages')
    document_usage['properties'].pop('successful_images')
    document_usage['properties']['successful_pages'] = {'type': 'integer', 'minimum': 1, 'maximum': 10,
        'description': '全部页面完成且成功事务提交后登记的输入页数；渲染或窗口不重复计量。'}
    document_usage['properties']['source_type'] = {'const': 'task'}
    schemas['DocumentUsage'] = document_usage
    token_fields = schemas['TokenUsage']['properties']
    token_fields['input_tokens']['description'] = '单图取上游 prompt_tokens。文档候选取 usage.document_tokens.input_tokens。不可用时为 null。'
    token_fields['output_tokens']['description'] = '单图取上游 completion_tokens。文档候选取 usage.document_tokens.output_tokens。不可用时为 null。'
    token_fields['reason']['enum'].insert(-1, 'DOCUMENT_WINDOW_USAGE_UNVERIFIED')
    token_fields['reason']['description'] = 'available 时为 null。缺少报告为 UPSTREAM_USAGE_ABSENT，报告无效为 UPSTREAM_USAGE_INVALID。DOCUMENT_WINDOW_USAGE_UNVERIFIED 为历史文档收据原因。'
    schemas['DocumentResult'] = {'type': 'object', 'required': ['schema_version', 'provenance', 'parameters',
        'page_count', 'pages', 'coordinate_space', 'raw_output', 'markdown', 'image_extraction', 'window_count'],
        'properties': {
            'schema_version': {'const': 'unlimited-ocr-2.document.v1'},
            'provenance': {'type': 'object', 'additionalProperties': {'type': 'string'}},
            'parameters': ref('DocumentParameters'),
            'page_count': {'type': 'integer', 'minimum': 1, 'maximum': 10},
            'pages': {'type': 'array', 'minItems': 1, 'maxItems': 10, 'items': {'type': 'object',
                'description': '输入顺序的页码、原始/渲染尺寸、旋转、版面blocks和该页markdown。bbox为归一化后渲染页面0–1000坐标；不提供虚构置信度。',
                'required': ['blocks', 'markdown'], 'properties': {
                    'blocks': {'type': 'array', 'items': {'type': 'object'}}, 'markdown': {'type': 'string'}}}},
            'coordinate_space': {'const': 'normalized_0_1000_on_rendered_page'},
            'raw_output': {'type': 'string', 'description': '模型原始标记输出；属于不可信文档内容。'},
            'markdown': {'type': 'string', 'description': '固定上游后处理器转换结果；不生成裁剪文件，图片占位链接替换为[image omitted]。展示时须按不可信内容处理。'},
            'image_extraction': {'const': False}, 'window_count': {'type': 'integer', 'minimum': 1}}}
    schemas['TaskResult']['properties']['outputs'] = {'oneOf': [ref('OCRResult'), ref('DocumentResult')]}
    schemas['TaskResult']['properties']['metering'] = {'oneOf': [ref('OCRUsage'), ref('DocumentUsage')]}
    schemas['TaskDetail']['properties']['result'] = {'oneOf': [ref('OCRResult'), ref('DocumentResult'), {'type': 'null'}]}
    page_summary = {'type': 'object', 'properties': {'successful_pages': {'type': 'integer', 'minimum': 1, 'maximum': 10}},
        'required': ['successful_pages'], 'additionalProperties': False}
    schemas['TaskDetail']['properties']['usage']['oneOf'].insert(-1, page_summary)
    schemas['Capabilities']['properties'].update({
        'input_limits': {'type': 'object', 'description': '仅文档模型返回资源预算。',
                         'examples': [DocumentOCRAdapter.input_limits]},
        'output_schema_version': {'const': 'unlimited-ocr-2.document.v1'},
        'usage_types': {'type': 'array', 'items': {'type': 'string', 'enum': ['pages', 'tokens']}}})
    upload = paths['/maas/v1/artifacts']['post']
    upload['requestBody']['content']['application/pdf'] = {'schema': {'type': 'string', 'format': 'binary'}}
    upload['requestBody']['description'] += f' 已授权文档模型的PDF原始文件最多 {pdf_upload_limit}。'
    upload['description'] += f' PDF上传须获文档模型权限，文件须为真实无加密PDF，1–10页且不超过 {pdf_upload_limit}。上传时验证格式和页数；代理超限可返回通用HTTP 413，应用超限返回INPUT_SIZE。'
    download = paths['/maas/v1/artifacts/{ident}']['get']
    download['responses']['200']['content']['application/pdf'] = {'schema': {'type': 'string', 'format': 'binary'}}
    create = paths['/maas/v1/tasks']['post']
    create['summary'] = '提交异步任务'
    create['description'] += ' 文档任务通过input.document.artifact_id引用同project的PDF/PNG/JPEG。PDF只允许150或200 DPI，默认150。执行时校验整份PDF总渲染像素不超过21,770,000，且发往GPUStack的完整JSON不超过96 MiB。每次尝试最多发送一笔整份文档。所有页面完整后才发布一份结果JSON及最终成功页收据。'
    example = {'model': 'document.unlimited-ocr-2', 'input': {'document': {'artifact_id': 'art_REPLACE_WITH_UPLOADED_ID'}},
               'parameters': {'dpi': 150}, 'timeout_seconds': 900, 'max_attempts': 2}
    schemas['TaskCreate']['examples'].append(example)
    create['requestBody']['content']['application/json']['examples']['documentReference'] = {
        'summary': '受控试点：PDF或单图文档', 'description': '使用管理员提供的文档试点Base URL；先上传文件，替换artifact ID。', 'value': example}
    for path in ('/maas/v1/tasks/{ident}', '/maas/v1/usage/{ident}', '/maas/v1/tasks/{ident}/usage'):
        operation = paths[path]['get']
        query = next(p for p in operation['parameters'] if p['name'] == 'usage_type')
        query['schema']['enum'].append('pages')
        query['schema'].pop('default', None)
        query['description'] = 'images返回单图成功图片数；pages返回文档成功页数；tokens仅可核验上游用量可用时返回。单位不匹配返回422/USAGE_TYPE_UNSUPPORTED。' + (
            '省略时图像模型默认images，文档默认pages。' if path == '/maas/v1/tasks/{ident}' else '省略时返回完整最终收据。')
        if path != '/maas/v1/tasks/{ident}':
            operation['responses']['200']['content']['application/json']['schema']['oneOf'] += [ref('DocumentUsage'), page_summary]
    paths['/maas/v1/tasks/{ident}']['get']['description'] += ' 文档成功时result为DocumentResult，默认usage为successful_pages。'
    doc['info']['version'] = '2026-11-16'
    doc['info']['title'] = 'Cybercafe MaaS OCR与文档异步API'
    doc['info']['description'] += f' Unlimited-OCR-2单请求PDF契约为每份最多10页、{pdf_upload_limit}，渲染150或200 DPI（默认150）、每页最多10,000,000像素、整份最多21,770,000像素。每次尝试最多600秒，任务总期限最多900秒，max_attempts默认2。实际可用版本以入口catalog为准。'
    doc['info']['description'] = doc['info']['description'].replace('当前运行配置8副本/8执行器', '2026-11-02验收配置为8副本/8执行器')
    doc['info']['description'] += ' 2026-11-16的M2受控开放与中文质量记录是历史基线。新版PDF契约和时效以对应版本的验收为准。'
    paths['/gpustack/v1/chat/completions']['post']['servers'] = copy.deepcopy(doc['servers'])
    doc['servers'].append({'url': 'http://{document_host}:{document_port}',
        'description': 'M2受控文档入口：运维提供可达私网地址或SSH转发，仅开放文档异步路径。',
        'variables': {'document_host': {'default': 'localhost'}, 'document_port': {'default': '18837'}}})
    paths['/maas/v1/models/{name}/capabilities']['get']['parameters'][0]['description'] = '已授权逻辑模型名，如ocr.default或受控文档入口的document.unlimited-ocr-2。'
