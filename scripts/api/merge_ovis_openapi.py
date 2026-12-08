"""Describe the OvisOCR3 multimodal model on the existing task, artifact, capabilities and usage routes."""
import json
from typing import get_args

from maas_platform.metering import UsageType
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
    schemas['OvisOCRParameters']['properties']['temperature'] = {
        'type': 'number',
        'minimum': 0,
        'maximum': 1,
        'default': 0.0,
        'title': 'Temperature',
        'description': '采样温度（0.0–1.0，默认 0.0）。',
    }
    schemas['OvisOCRParameters']['properties']['response_format']['description'] = (
        '可选输出格式约束：text、json_object 或 json_schema（json_schema 序列化后不超过 16384 字节）。'
    )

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
        'description': (
            '按 model 校验。PP-OCRv4 支持 return_boxes；'
            'OvisOCR3 支持 max_tokens、temperature、response_format；'
            'Unlimited-OCR-2 PDF 仅支持 150 或 200 DPI（默认 150）。'
        ),
    }
    schemas['TaskCreate']['properties']['model']['description'] = (
        '已授权模型名：PP-OCRv4（ocr.default）、OvisOCR3（ocr.ovisocr3）或 Unlimited-OCR-2（document.unlimited-ocr-2）。'
    )

    schemas['TaskResult']['properties']['outputs'] = {
        'oneOf': [ref('OCRResult'), ref('OvisOCRResult'), ref('DocumentResult')],
    }
    detail_result = schemas['TaskDetail']['properties']['result']['oneOf']
    if ref('OvisOCRResult') not in detail_result:
        detail_result.insert(-1, ref('OvisOCRResult'))

    schemas['Capabilities']['properties']['output_schema_version'] = {
        'type': 'string',
        'example': 'unlimited-ocr-2.document.v1',
        'description': (
            '部分模型返回输出契约版本号（当前包括 unlimited-ocr-2.document.v1、ovisocr3.text.v1）。'
            '版本号会随新模型接入扩展，调用方应按字符串兼容，对未识别版本做兜底处理。'
        ),
    }
    schemas['Capabilities']['properties']['usage_types'] = {
        'type': 'array',
        'items': {'type': 'string', 'enum': list(get_args(UsageType))},
    }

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
    create = paths['/maas/v1/tasks']['post']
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
    create['x-codeSamples'].append(
        {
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
        }
    )

    task_detail_examples = paths['/maas/v1/tasks/{ident}']['get']['responses']['200']['content']['application/json'].setdefault(
        'examples', {}
    )
    task_detail_examples['ovisTokens'] = {
        'summary': 'usage_type=tokens（按 token 计量）',
        'description': '有可核验的上游 token 用量时，usage 返回 input_tokens 和 output_tokens。',
        'value': {
            'id': 'task_ovis_example',
            'model': 'ocr.ovisocr3',
            'revision': 'ovis-registry-r1',
            'attempts': 1,
            'result_artifact_id': 'art_ovis_result_example',
            'deadline': '2026-11-02T10:00:03.592022Z',
            'created_at': '2026-11-02T09:58:03.592022Z',
            'updated_at': '2026-11-02T09:58:04.886218Z',
            'execution_state': 'COMPLETED',
            'status': 'SUCCEEDED',
            'error': None,
            'result': {'text': '{"report_id":"QSR-2026-0410","ticket_count":128}'},
            'usage': {'input_tokens': 512, 'output_tokens': 64},
            'input_artifact': {
                'id': 'art_ovis_input_example',
                'expires_at': '2026-11-03T09:58:03Z',
                'deleted_at': None,
                'status': 'AVAILABLE',
            },
            'result_artifact': {
                'id': 'art_ovis_result_example',
                'expires_at': '2026-11-03T09:58:05Z',
                'deleted_at': None,
                'status': 'AVAILABLE',
            },
        },
    }

    paths['/maas/v1/tasks/{ident}']['get']['description'] += (
        '\n- `OvisOCR3` 的内联结果类型为 `OvisOCRResult`；省略 `usage_type` 返回完整 `OCRUsage` 收据（同时包含 `successful_images` 与 `tokens`），'
        '也可传 `usage_type=images` 或 `usage_type=tokens` 仅获取单维度摘要。'
    )
    paths['/maas/v1/tasks/{ident}/usage']['get']['description'] += (
        '\n- `OvisOCR3` 同时记录 `successful_images` 与真实上游 `tokens`（`input_tokens` 已含图片视觉 token 与 prompt token），'
        '收据 `model` 统一为 `ocr.ovisocr3`；截断或失败任务不计费。'
    )
