"""Describe the document model on the existing task, artifact and usage routes."""
import copy

from maas_platform.document_ocr import DocumentInput, DocumentParameters
from maas_platform.documents import MAX_PDF_BYTES


def merge_document(doc):
    schemas, paths = doc['components']['schemas'], doc['paths']
    pdf_upload_limit = f'{MAX_PDF_BYTES // 1024**2} MiB（{MAX_PDF_BYTES:,} 字节）'
    url_limits = f'PDF 最多 {pdf_upload_limit}，PNG/JPEG 默认最多 10 MiB。下载总时限为 10 秒。'
    ref = lambda name: {'$ref': '#/components/schemas/' + name}

    for model in (DocumentInput, DocumentParameters):
        schema = model.model_json_schema(ref_template='#/components/schemas/{model}')
        for name, definition in schema.pop('$defs', {}).items():
            schemas.setdefault(name, definition)
        schemas[model.__name__] = schema

    schemas['DocumentInput']['description'] = 'Unlimited-OCR-2 的 PDF/PNG/JPEG 输入。'
    schemas['DocumentInput']['properties']['document']['description'] = (
        'artifact_id、document_base64 或 document_url 三选一。'
        '支持引用同 project 已上传的未过期文件、内嵌 Base64 或从公开 URL 下载。'
    )
    schemas['InlineDocument']['properties']['document_base64']['description'] = (
        '严格的裸 Base64 或 PDF/PNG/JPEG data URL。解码后默认最多 10 MiB。'
    )
    schemas['URLDocument']['properties']['document_url']['description'] = (
        f'公开 HTTP(S) 文件 URL。MaaS 在受理前下载并校验。{url_limits}'
    )
    schemas['DocumentParameters']['description'] = 'Unlimited-OCR-2 文档参数。'
    schemas['DocumentParameters']['properties']['dpi']['description'] = (
        'PDF 渲染分辨率（仅允许 150 或 200，默认 150，对 PDF 传入其他值返回 422/INPUT_INVALID）；'
        'PNG/JPEG 忽略此参数并保留原始像素（Schema 范围 72–300）。'
    )

    schemas['TaskCreate']['properties']['input'] = {'anyOf': [ref('OCRInput'), ref('DocumentInput')]}
    schemas['TaskCreate']['properties']['parameters'] = {
        'anyOf': [ref('OCRParameters'), ref('DocumentParameters')],
        'default': {},
        'description': '按 model 校验参数。',
    }
    document_usage = copy.deepcopy(schemas['OCRUsage'])
    document_usage['required'].remove('successful_images')
    document_usage['required'].append('successful_pages')
    document_usage['properties'].pop('successful_images')
    document_usage['properties']['successful_pages'] = {
        'type': 'integer',
        'minimum': 1,
        'maximum': 10,
        'description': '全部页面完成且成功提交后登记的输入页数（含空白页）；渲染和分窗不重复计量。',
    }
    document_usage['properties']['source_type'] = {'const': 'task'}
    metering_example = {
        'id': 'usage_task_task_example_document',
        'status': 'final',
        'source_type': 'task',
        'source_id': 'task_example_document',
        'model': 'document.unlimited-ocr-2',
        'revision': 'example-document-r1',
        'successful_pages': 2,
        'tokens': {
            'status': 'available',
            'input_tokens': 1536,
            'output_tokens': 128,
            'source': 'upstream_reported',
            'reason': None,
        },
        'recorded_at': '2026-12-07T00:00:00Z',
    }
    document_usage['examples'] = [metering_example]
    schemas['DocumentUsage'] = document_usage

    token_fields = schemas['TokenUsage']['properties']
    token_fields['input_tokens']['description'] = '单图取上游 prompt_tokens，文档取 usage.document_tokens.input_tokens；不可用时为 null。'
    token_fields['output_tokens']['description'] = '单图取上游 completion_tokens，文档取 usage.document_tokens.output_tokens；不可用时为 null。'
    token_fields['reason']['description'] = (
        'available 时为 null；已知不可用原因包括 UPSTREAM_USAGE_ABSENT（上游未返回）、'
        'UPSTREAM_USAGE_INVALID（上游返回无效）和 DOCUMENT_WINDOW_USAGE_UNVERIFIED（历史未核验文档窗口用量）。'
        '原因码可能扩展，调用方应以 status == "unavailable" 为准，对未列出的原因码做默认兜底。'
    )

    schemas['DocumentLayoutBlock'] = {
        'type': 'object',
        'additionalProperties': False,
        'description': 'Unlimited-OCR-2 解析出的单页版面块。',
        'required': ['label', 'bbox', 'level', 'content', 'merge_prev'],
        'properties': {
            'label': {
                'type': 'string',
                'example': 'text',
                'description': '版面块类别（常见如 title、text、table、image、header、footer、equation、cross_*、append_*、__raw__）。模型升级可能输出新标签，调用方应对未列出的标签做默认兜底处理。',
            },
            'bbox': {
                'anyOf': [
                    {
                        'type': 'array',
                        'minItems': 4,
                        'maxItems': 4,
                        'items': {'type': 'integer', 'minimum': 0, 'maximum': 1000},
                    },
                    {'type': 'null'},
                ],
                'description': '渲染页归一化 0–1000 坐标 [x1, y1, x2, y2]；无框时为 null。',
            },
            'level': {
                'anyOf': [{'type': 'integer', 'minimum': 0}, {'type': 'null'}],
                'description': '标题层级（仅部分 title 块有值，其余为 null）。',
            },
            'content': {
                'type': 'string',
                'description': '块正文或表格 HTML 内容。',
            },
            'merge_prev': {
                'type': 'boolean',
                'description': '是否标记为与前一块合并。',
            },
        },
    }

    schemas['DocumentResult'] = {
        'type': 'object',
        'description': 'Unlimited-OCR-2 文档解析输出。',
        'required': [
            'schema_version',
            'provenance',
            'parameters',
            'page_count',
            'pages',
            'coordinate_space',
            'raw_output',
            'markdown',
            'image_extraction',
            'window_count',
        ],
        'properties': {
            'schema_version': {'const': 'unlimited-ocr-2.document.v1'},
            'provenance': {'type': 'object', 'additionalProperties': {'type': 'string'}},
            'parameters': ref('DocumentParameters'),
            'page_count': {'type': 'integer', 'minimum': 1, 'maximum': 10},
            'pages': {
                'type': 'array',
                'minItems': 1,
                'maxItems': 10,
                'items': {
                    'type': 'object',
                    'description': '按输入页序返回；纯白 PDF 页保留原位置，blocks 为空数组，markdown 为空字符串。',
                    'required': ['number', 'blocks', 'markdown'],
                    'properties': {
                        'number': {'type': 'integer', 'minimum': 1, 'maximum': 10, 'description': '从 1 开始的输入页码。'},
                        'blocks': {'type': 'array', 'items': ref('DocumentLayoutBlock')},
                        'markdown': {'type': 'string'},
                    },
                },
            },
            'coordinate_space': {'const': 'normalized_0_1000_on_rendered_page'},
            'raw_output': {'type': 'string', 'description': '原样保留的模型标记输出（页标记可能偏移，逐页请读 pages）；展示时按不可信内容处理。'},
            'markdown': {'type': 'string', 'description': '按恢复后输入页序生成的整份 Markdown（图片占位替换为 [image omitted]）；展示时按不可信内容处理。'},
            'image_extraction': {'const': False},
            'window_count': {'type': 'integer', 'minimum': 1},
        },
    }

    schemas['TaskResult']['properties']['outputs'] = {'oneOf': [ref('OCRResult'), ref('DocumentResult')]}
    schemas['TaskResult']['properties']['metering'] = {'oneOf': [ref('OCRUsage'), ref('DocumentUsage')]}
    schemas['TaskDetail']['properties']['result'] = {'oneOf': [ref('OCRResult'), ref('DocumentResult'), {'type': 'null'}]}

    page_summary = {
        'type': 'object',
        'properties': {'successful_pages': {'type': 'integer', 'minimum': 1, 'maximum': 10}},
        'required': ['successful_pages'],
        'additionalProperties': False,
    }
    usage_one_of = schemas['TaskDetail']['properties']['usage']['oneOf']
    usage_one_of[-1:-1] = [ref('DocumentUsage'), page_summary]

    upload = paths['/maas/v1/artifacts']['post']
    upload['requestBody']['content']['application/pdf'] = {'schema': {'type': 'string', 'format': 'binary'}}
    upload['requestBody']['description'] += f' 已授权文档模型的 PDF 原始文件上限 {pdf_upload_limit}。'
    upload['description'] += (
        f'\n- 上传 `application/pdf` 须具备文档模型权限，文件须为无加密有效 PDF（1–10 页、≤ {pdf_upload_limit}）；'
        '网关代理超限可返回通用 `413`，应用超限返回 `INPUT_SIZE`。'
    )
    download_content = paths['/maas/v1/artifacts/{ident}']['get']['responses']['200']['content']
    download_content['application/pdf'] = {'schema': {'type': 'string', 'format': 'binary'}}
    page_size = {
        'width': 625, 'height': 834, 'source_width': 300, 'source_height': 400,
        'source_unit': 'pdf_point', 'rotation_degrees': 0,
    }
    download_content['application/json'].setdefault('examples', {})['documentResult'] = {
        'summary': 'Unlimited-OCR-2 两页 PDF 结果与用量收据',
        'description': '示例为一份两页 PDF，第二页为空白页。metering 计 2 个成功页。ID、版本和用量均为演示值。',
        'value': {
            'outputs': {
                'schema_version': 'unlimited-ocr-2.document.v1',
                'provenance': {
                    'model_revision': 'example-model-revision',
                    'runtime_image_digest': 'sha256:' + '0' * 64,
                    'document_profile': 'example-document-profile',
                    'postprocessor_revision': 'example-postprocessor-revision',
                    'postprocessor_sha256': '0' * 64,
                },
                'parameters': {'dpi': 150},
                'page_count': 2,
                'pages': [
                    {
                        'number': 1,
                        **page_size,
                        'blocks': [{
                            'label': 'text', 'bbox': [10, 20, 500, 120], 'level': None,
                            'content': '示例正文', 'merge_prev': False,
                        }],
                        'markdown': '示例正文',
                    },
                    {'number': 2, **page_size, 'blocks': [], 'markdown': ''},
                ],
                'coordinate_space': 'normalized_0_1000_on_rendered_page',
                'raw_output': '<PAGE><BLOCK>text[10,20,500,120]<FORK>示例正文<PAGE>',
                'markdown': '示例正文',
                'image_extraction': False,
                'window_count': 1,
            },
            'model_revision': metering_example['revision'],
            'attempt': 1,
            'metering': metering_example,
        },
    }

    create = paths['/maas/v1/tasks']['post']
    doc_rule = (
        '- **多页文档解析（`Unlimited-OCR-2` / `document.unlimited-ocr-2`）**：'
        '`input.document` 支持 PDF、PNG 或 JPEG，使用 `artifact_id`、`document_base64` 或 `document_url` 三选一。'
        'Base64 解码后各格式默认最多 10 MiB。'
        f'通过 `document_url` 下载时，{url_limits}'
        '文档 URL 与图片 URL 共用公网地址检查和并发槽位。下载、校验并保存成功后才受理任务。'
        'PDF 渲染 `dpi` 仅允许 `150` 或 `200`（默认 `150`），'
        '执行时校验每页 ≤ 10,000,000 像素、整份总像素 ≤ 21,770,000 且发往上游的完整 JSON ≤ 96 MiB；'
        '每次尝试最多 600 秒。任务总期限可设为 1–3,600 秒，默认 900 秒。所有页面完整后才发布结果 JSON 与成功页收据。'
    )
    create['description'] = create['description'].replace(
        '- **多页文档解析（`Unlimited-OCR-2` / `document.unlimited-ocr-2`）**：在文档合并模块补充规则。',
        doc_rule,
    )

    example = {
        'model': 'Unlimited-OCR-2',
        'input': {'document': {'artifact_id': 'art_REPLACE_WITH_UPLOADED_ID'}},
        'parameters': {'dpi': 150},
        'timeout_seconds': 900,
        'max_attempts': 2,
    }
    schemas['TaskCreate']['examples'].append(example)
    create['requestBody']['content']['application/json']['examples']['documentReference'] = {
        'summary': '文档解析 · Unlimited-OCR-2：PDF 或单图文档',
        'description': '先通过 POST /maas/v1/artifacts 上传 PDF 或图片，再替换为返回的 artifact ID。',
        'value': example,
    }
    create_examples = create['requestBody']['content']['application/json']['examples']
    inline_image = create_examples['inlineBase64']['value']['input']['image']['image_base64']
    create_examples['documentBase64'] = {
        'summary': '文档解析 · Unlimited-OCR-2 内嵌 Base64',
        'description': '示例内嵌单张 PNG。提交 PDF 时可使用 data:application/pdf;base64, 后接完整 Base64。',
        'value': {**example, 'input': {'document': {'document_base64': inline_image}}},
    }
    create_examples['documentUrl'] = {
        'summary': '文档解析 · Unlimited-OCR-2 公网文档 URL',
        'description': '请替换为 MaaS 可直接下载的公开 PDF、PNG 或 JPEG 地址。',
        'value': {**example, 'input': {'document': {'document_url': 'https://example.org/replace-with-document.pdf'}}},
    }

    schemas['UsageList']['properties']['items']['items']['oneOf'].append(ref('DocumentUsage'))
    usage_list_examples = paths['/maas/v1/usages']['get']['responses']['200']['content']['application/json'].setdefault(
        'examples', {}
    )
    existing_items = usage_list_examples.get('usagePage', {}).get('value', {}).get('items', [])
    usage_list_examples['usagePage'] = {
        'summary': '分页查询收据列表（异步单图 / 同步单图 / 文档任务）',
        'description': (
            '按 (created_at ASC, id ASC) 返回本页收据，同一列表可同时包含 OCRUsage 与 DocumentUsage。'
            '前两条单图收据取自脱敏历史样本，第三条文档收据为演示值。'
        ),
        'value': {
            'items': [*existing_items, metering_example],
            'next_cursor': None,
            'has_more': False,
        },
    }

    for path in ('/maas/v1/usages/{ident}', '/maas/v1/tasks/{ident}/usage'):
        media = paths[path]['get']['responses']['200']['content']['application/json']
        media['schema']['oneOf'].append(ref('DocumentUsage'))
        media.setdefault('examples', {})['documentUsage'] = {
            'summary': 'Unlimited-OCR-2 文档任务完整收据',
            'value': metering_example,
        }

    paths['/maas/v1/tasks/{ident}']['get']['responses']['200']['content']['application/json'].setdefault('examples', {})[
        'documentReceipt'
    ] = {
        'summary': 'Unlimited-OCR-2 缺省（省略 usage_type，返回完整 DocumentUsage 收据）',
        'description': '文档任务成功时，省略 usage_type 同时返回 successful_pages、tokens 与收据 id；ID、版本和用量为演示值。',
        'value': {
            'id': 'task_example_document',
            'model': 'document.unlimited-ocr-2',
            'revision': 'example-document-r1',
            'attempts': 1,
            'result_artifact_id': 'art_document_result_example',
            'deadline': '2026-12-07T00:15:00Z',
            'created_at': '2026-12-07T00:00:00Z',
            'updated_at': '2026-12-07T00:00:12Z',
            'execution_state': 'COMPLETED',
            'status': 'SUCCEEDED',
            'error': None,
            'result': download_content['application/json']['examples']['documentResult']['value']['outputs'],
            'usage': metering_example,
            'input_artifact': {
                'id': 'art_document_input_example',
                'expires_at': '2026-12-08T00:00:00Z',
                'deleted_at': None,
                'status': 'AVAILABLE',
            },
            'result_artifact': {
                'id': 'art_document_result_example',
                'expires_at': '2026-12-08T00:00:12Z',
                'deleted_at': None,
                'status': 'AVAILABLE',
            },
        },
    }

    paths['/maas/v1/tasks/{ident}']['get']['description'] += (
        '\n- `Unlimited-OCR-2` 的内联结果类型为 `DocumentResult`，省略 `usage_type` 返回完整 `DocumentUsage` 收据（同时包含 `successful_pages` 与 `tokens`）；'
        '无法确认 PDF 页位时任务失败，`error.code` 为 `OUTPUT_INVALID`。'
    )

    doc_info_rule = (
        '### 2. 文件大小限制\n\n'
        '按原始文件的字节数计算。异步任务使用 Base64 时按解码后的大小计算，使用 URL 时按实际下载的大小计算。\n\n'
        '```\n'
        '提交方式              PNG / JPEG    PDF\n'
        '内嵌文件  Base64      10 MiB        10 MiB\n'
        f'远程下载  URL         10 MiB        {MAX_PDF_BYTES // 1024**2} MiB\n'
        f'文件上传  artifact    10 MiB        {MAX_PDF_BYTES // 1024**2} MiB\n'
        '```\n\n'
        '提交 `Base64` 文件须同时满足 JSON 请求体和文件大小限制。\n\n'
        'URL 下载总时限为 `10 秒`。若无法在时限内下载完成，建议先上传文件，再通过 `artifact_id` 提交任务。\n\n'
        '使用 `POST /maas/v1/artifacts` 上传文件时，请求体为文件原始字节。\n\n'
        '### 3. 图片处理限制\n\n'
        'PNG、JPEG 图片的宽 × 高不得超过 `20,000,000` 像素（2,000 万像素）。\n\n'
        '### 4. PDF 处理限制（`Unlimited-OCR-2`）\n\n'
        '```\n'
        '文档页数　　　    1–10 页\n'
        '渲染分辨率　　    150 或 200 DPI，默认 150 DPI\n'
        '单页渲染像素　    最多 10,000,000 像素\n'
        '整份渲染总像素    最多 21,770,000 像素\n'
        '单次尝试超时　    600 秒\n'
        '任务总期限　　    默认 900 秒，可设为 1–3,600 秒\n'
        '```\n\n'
        'PDF 须同时满足文件大小、页数和像素限制。若渲染总像素超限，可降低渲染分辨率或减少文档页数。\n\n'
        f'1 MiB = 1,048,576 字节，{MAX_PDF_BYTES // 1024**2} MiB = {MAX_PDF_BYTES:,} 字节。'
        '以上请求体和文件大小限制为服务默认配置。'
    )
    doc['info']['description'] = doc['info']['description'].replace(
        '- `Unlimited-OCR-2` 单请求 PDF 契约待文档模块合并补充。',
        doc_info_rule,
    )
