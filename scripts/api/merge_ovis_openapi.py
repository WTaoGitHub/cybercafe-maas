"""Describe the OvisOCR3 multimodal model on the existing task, artifact, capabilities and usage routes."""
import json

from maas_platform.ovis_ocr import OvisOCRInput, OvisOCRParameters


def merge_ovis(doc):
    schemas, paths = doc['components']['schemas'], doc['paths']
    ref = lambda name: {'$ref': '#/components/schemas/' + name}

    for model in (OvisOCRInput, OvisOCRParameters):
        schema = model.model_json_schema(ref_template='#/components/schemas/{model}')
        for def_name, def_schema in schema.pop('$defs', {}).items():
            schemas.setdefault(def_name, def_schema)
        schemas[model.__name__] = schema

    schemas['OvisOCRInput']['description'] = 'OvisOCR3 单图多模态输入（支持 artifact_id、image_base64 或 image_url，及可选自定义 prompt）。'
    schemas['OvisOCRInput']['properties']['image']['description'] = '单张 PNG/JPEG 图片：artifact_id、image_base64 或 image_url 三选一。'
    schemas['OvisOCRInput']['properties']['prompt']['description'] = '可选自定义提示词（1–8000 字符，禁止纯空白）；省略时默认执行纯文本 OCR。'

    schemas['OvisOCRParameters']['description'] = 'OvisOCR3 生成控制参数（enable_thinking 固定关闭，不对外开放）。'
    schemas['OvisOCRParameters']['properties']['max_tokens']['description'] = '最大输出 token 数（1–8192，默认 4096；转发上游时映射为 max_completion_tokens）。'
    schemas['OvisOCRParameters']['properties']['temperature']['description'] = '采样温度（0.0–1.0，默认 0.0）。'
    schemas['OvisOCRParameters']['properties']['response_format']['description'] = '可选输出格式约束：text、json_object 或 json_schema（json_schema 序列化后不超过 16384 字节）。'

    schemas['OvisOCRResult'] = {
        'type': 'object',
        'description': 'OvisOCR3 异步任务识别输出（仅在 finish_reason=stop 时成功返回）。',
        'required': ['text'],
        'additionalProperties': False,
        'properties': {
            'text': {
                'type': 'string',
                'description': '模型返回的纯文本、Markdown 或 JSON 字符串内容。',
            },
        },
        'examples': [
            {'text': '{"report_id":"QSR-2026-0410","ticket_count":128}'},
        ],
    }

    # OvisOCRInput with only `image` also satisfies OCRInput, so use anyOf instead of oneOf.
    schemas['TaskCreate']['properties']['input'] = {
        'anyOf': [ref('OCRInput'), ref('OvisOCRInput'), ref('DocumentInput')],
        'description': '按 model 校验：PP-OCRv4 使用 OCRInput，OvisOCR3 使用 OvisOCRInput，Unlimited-OCR-2 使用 DocumentInput。',
    }
    schemas['TaskCreate']['properties']['parameters'] = {
        'anyOf': [ref('OCRParameters'), ref('OvisOCRParameters'), ref('DocumentParameters')],
        'default': {},
        'description': '按 model 校验。PP-OCRv4 支持 return_boxes；OvisOCR3 支持 max_tokens、temperature、response_format；Unlimited-OCR-2 PDF仅支持150或200 DPI，默认150。',
    }
    schemas['TaskCreate']['properties']['model']['description'] = (
        '已授权逻辑模型名：PP-OCRv4（ocr.default）、OvisOCR3（ocr.ovisocr3）或受控试点 Unlimited-OCR-2（document.unlimited-ocr-2）。'
    )

    schemas['TaskResult']['properties']['outputs'] = {
        'oneOf': [ref('OCRResult'), ref('OvisOCRResult'), ref('DocumentResult')],
    }
    detail_result = schemas['TaskDetail']['properties']['result']['oneOf']
    if ref('OvisOCRResult') not in detail_result:
        detail_result.insert(-1, ref('OvisOCRResult'))

    schemas['Capabilities']['properties']['output_schema_version'] = {
        'type': 'string',
        'enum': ['unlimited-ocr-2.document.v1', 'ovisocr3.text.v1'],
        'description': '部分模型返回输出契约版本号（如 ovisocr3.text.v1 或 unlimited-ocr-2.document.v1）。',
    }
    schemas['Capabilities']['properties']['usage_types'] = {
        'type': 'array',
        'items': {'type': 'string', 'enum': ['images', 'pages', 'tokens']},
    }

    create = paths['/maas/v1/tasks']['post']
    create['description'] += (
        ' OvisOCR3（ocr.ovisocr3）同样使用此接口：input 支持三类单张图片及可选 prompt（1–8000 字符），'
        'parameters 支持 max_tokens（1–8192）、temperature（0.0–1.0）和 response_format（text / json_object / ≤16384B json_schema），'
        'enable_thinking 固定关闭；成功后 result 为 OvisOCRResult（{"text": "..."}），计量同时记录 successful_images 与真实上游 tokens。'
    )

    ovis_json_object_example = {
        'model': 'OvisOCR3',
        'input': {
            'image': {'image_url': 'https://example.org/replace-with-public-invoice.png'},
            'prompt': 'Extract report_id, ticket_count, average_resolution_time, and status as JSON.',
        },
        'parameters': {
            'max_tokens': 1024,
            'temperature': 0,
            'response_format': {'type': 'json_object'},
        },
        'timeout_seconds': 120,
        'max_attempts': 1,
    }
    ovis_json_schema_example = {
        'model': 'OvisOCR3',
        'input': {
            'image': {'artifact_id': 'art_REPLACE_WITH_UPLOADED_ID'},
            'prompt': 'Extract Report ID, Ticket count (integer), Average resolution time, and Status from the image.',
        },
        'parameters': {
            'max_tokens': 1024,
            'temperature': 0,
            'response_format': {
                'type': 'json_schema',
                'json_schema': {
                    'name': 'service_report_fields',
                    'strict': True,
                    'schema': {
                        'type': 'object',
                        'properties': {
                            'report_id': {'type': 'string'},
                            'ticket_count': {'type': 'integer'},
                            'average_resolution_time': {'type': 'string'},
                            'status': {'type': 'string'},
                        },
                        'required': ['report_id', 'ticket_count', 'average_resolution_time', 'status'],
                        'additionalProperties': False,
                    },
                },
            },
        },
        'timeout_seconds': 120,
        'max_attempts': 1,
    }

    schemas['TaskCreate']['examples'].extend([ovis_json_object_example, ovis_json_schema_example])
    create_examples = create['requestBody']['content']['application/json']['examples']
    create_examples['ovisJsonObject'] = {
        'summary': 'OvisOCR3：公网 image_url + 自定义 prompt + json_object',
        'description': '提交 OvisOCR3 多模态任务，使用公网图片地址、自定义抽取指令和 JSON 对象输出约束。',
        'value': ovis_json_object_example,
    }
    create_examples['ovisJsonSchema'] = {
        'summary': 'OvisOCR3：artifact_id + 自定义 prompt + json_schema',
        'description': '提交 OvisOCR3 多模态任务，使用已上传图片 artifact 与受约束 JSON Schema 解码。',
        'value': ovis_json_schema_example,
    }
    create['x-codeSamples'].append({
        'lang': 'Shell',
        'label': 'curl：OvisOCR3 结构化抽取',
        'source': (
            '# OvisOCR3（ocr.ovisocr3）统一走 /maas/v1/tasks。\n'
            'IDEMPOTENCY_KEY="$(python3 -c \'import uuid; print(uuid.uuid4())\')"\n'
            'curl -i --request POST \\\n'
            '  --url "$MAAS_BASE_URL/maas/v1/tasks" \\\n'
            '  --header "Authorization: Bearer $MAAS_API_KEY" \\\n'
            '  --header \'Accept: application/json\' \\\n'
            '  --header \'Content-Type: application/json\' \\\n'
            '  --header "Idempotency-Key: $IDEMPOTENCY_KEY" \\\n'
            f"  --data '{json.dumps(ovis_json_object_example, ensure_ascii=False, indent=2)}'\n"
        ),
    })

    ocr_shortcut = paths['/maas/v1/ocr']['post']
    ocr_shortcut['description'] = (
        '仅受理标准 OCR 驱动（PP-OCRv4 / ocr.default）；提交 OvisOCR3 或其他模型返回 422/INPUT_INVALID，'
        '请直接使用 POST /maas/v1/tasks。' + ocr_shortcut['description']
    )

    paths['/maas/v1/tasks/{ident}']['get']['description'] += (
        ' OvisOCR3 成功时 result 为 OvisOCRResult；省略 usage_type 仍默认返回 successful_images，'
        '获取真实 token 请传 usage_type=tokens 或查 /usage。'
    )
    paths['/maas/v1/tasks/{ident}/usage']['get']['description'] += (
        ' OvisOCR3 同时记录 successful_images 与真实上游 tokens（input_tokens 已含图片视觉 token 与 prompt token），'
        '收据 model 统一为 ocr.ovisocr3，请按收据 id 去重；截断或失败任务不计费。'
    )
    paths['/maas/v1/models/{name}/capabilities']['get']['parameters'][0]['description'] = (
        '已授权逻辑模型名（对外 ID 或内部逻辑名均可），如 PP-OCRv4（ocr.default）、OvisOCR3（ocr.ovisocr3）'
        '或受控文档入口的 Unlimited-OCR-2（document.unlimited-ocr-2）。'
    )
    doc['info']['version'] = '2026-12-02'
