"""Export the customer OpenAPI 3.1 contract from implemented schemas and routes."""
import base64
import copy
from io import BytesIO
import json
import sys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from maas_platform.consumer_ocr import AsyncConsumerOCRRequest
from maas_platform.chat_connector import (CHAT_IMAGE_ROLES, CHAT_TOKEN_LIMITS, ChatRequest as TextChatRequest,
                                           VISION_CHAT_MODEL as VISION_CHAT_KEY, VisionChatRequest)
from maas_platform.model_detail import ModelDetail
from maas_platform.model_ids import MODEL_ID_PATTERN, UNLISTED_MODELS, external_model_id
from maas_platform.responses_connector import (
    DEFAULT_OUTPUT_TOKENS, MAX_INLINE_IMAGES, RESPONSE_IMAGE_ROLES, TEXT_MODEL as TEXT_KEY, TEXT_OUTPUT_TOKENS,
    VISION_CHAT_MAX_PIXELS, VISION_CHAT_MODELS, VISION_MODELS, NVFP4_MODEL, ResponsesRequest, SchemaNode,
)
from maas_platform.ocr_connector import OCRInput, OCRParameters, OCRResult
from maas_platform.schemas import (
    DEFAULT_MAX_ATTEMPTS, MAX_ATTEMPTS, TASK_DETAIL_PATH, ApiError, ModelList, TaskArtifactSummary,
    TaskCreate, TaskDetail, TaskResponse, TaskView,
)
from maas_platform.usage_requests import REQUEST_ID


def request_ids(*keys):
    """An unmapped model has just one accepted spelling."""
    return list(dict.fromkeys(name for key in keys for name in (external_model_id(key), key)))


# Publish only the usage dimensions covered by the customer examples.
USAGE_TYPES = ['images', 'tokens']
TEXT_MODEL = external_model_id(TEXT_KEY)
VISION_CHAT_MODEL = external_model_id(VISION_CHAT_KEY)
LISTED_VISION_KEYS = [key for key in VISION_MODELS if key not in UNLISTED_MODELS]
LISTED_VISION_MODELS = [external_model_id(key) for key in LISTED_VISION_KEYS]
NVFP4_ID = external_model_id(NVFP4_MODEL)
VISION_NAMES = '、'.join(f'`{name}`' for name in LISTED_VISION_MODELS)
GENERATION_MODELS = f'`{TEXT_MODEL}`、{VISION_NAMES}'
HTTP_SERVER_URL = 'http://maas-service:18831'


def obj(properties, required=(), **kw):
    return {'type': 'object', 'properties': properties, 'required': list(required), **kw}


def ref(name):
    return {'$ref': '#/components/schemas/' + name}


def href(name):
    return {'$ref': '#/components/headers/' + name}


def pref(name):
    return {'$ref': '#/components/parameters/' + name}


def rref(name):
    return {'$ref': '#/components/responses/' + name}


def string(description, **kw):
    return {'type': 'string', 'description': description, **kw}


def json_response(description, schema, headers=None):
    resp = {'description': description, 'content': {'application/json': {'schema': schema}}}
    if headers is not None:
        resp['headers'] = headers
    return resp


S = {}
for model in (ResponsesRequest, ModelList, ModelDetail, TaskCreate, TaskView, TaskResponse, TaskDetail, TaskArtifactSummary, ApiError,
              AsyncConsumerOCRRequest, OCRInput, OCRParameters, OCRResult):
    schema = model.model_json_schema(ref_template='#/components/schemas/{model}')
    S.update(schema.pop('$defs', {}))
    S[model.__name__] = schema

# The static contract covers generation and standard OCR. Other authorized
# protocols can add fields to limits without enumerating their parameters here.
for key in ('pdf', 'max_prompt_chars'):
    del S['ModelLimits']['properties'][key]
del S['PdfLimits']

canonical_model_note = '规范逻辑模型名。例如，提交 PP-OCRv4 时返回 ocr.default。'
max_attempts_note = (
    f'适用于所有异步任务。每个任务默认最多尝试 {DEFAULT_MAX_ATTEMPTS} 次，可设为 1–{MAX_ATTEMPTS} 次，包含首次尝试。'
    '后台执行结果无法确认且仍有剩余次数时，任务可按原任务 ID 重新排队。'
)

notes = {
    'ModelList': {
        'object': '列表类型，固定为 list。',
        'data': '当前凭据可见的模型，按对外模型 ID 排序，可为空。',
    },
    'ListedModel': {
        'id': 'MaaS 对外模型 ID，区分大小写。',
        'object': '类型固定为 model。',
        'created': '上游路由创建时间（Unix 秒），不能用于判断调用能力是否变化。',
        'owned_by': '上游报告的模型所有者。',
    },
    'TaskArtifactSummary': {
        'id': '文件 ID。关联元数据不可用时为 null。',
        'expires_at': '下载到期时间。关联元数据不可用时为 null。',
        'deleted_at': '数据库记录的清理时间。无清理记录时为 null。',
        'status': ('AVAILABLE 表示未到期且未登记清理，EXPIRED 表示已到期且未登记清理，'
                   'DELETED 表示已登记清理，METADATA_UNAVAILABLE 表示关联元数据不可确认。'),
    },
    'TaskCreate': {
        'model': '已授权的 PP-OCRv4 或其兼容名 ocr.default。',
        'input': '按模型校验输入。',
        'parameters': '使用 return_boxes 指定是否返回文字坐标。',
        'timeout_seconds': '自受理开始的任务总期限，包含排队、执行、重试与结果保存。调用方可指定 1–3,600 秒。PP-OCRv4 默认 120 秒。',
        'max_attempts': max_attempts_note,
    },
    'TaskView': {
        'id': '任务 ID。',
        'model': canonical_model_note,
        'revision': '提交时绑定的模型版本。',
        'state': '任务状态；HTTP 200 不代表任务成功。UNKNOWN 为内部活动状态，不是任务 state。',
        'attempts': '领取次数，不一定等于真实 GPU 执行次数。',
        'result_artifact_id': '成功结果文件 ID，否则为 null；需单独下载或通过任务详情读取。',
        'error_code': '失败原因代码（如 DEADLINE_EXCEEDED、UNKNOWN_BACKEND_ACTIVITY），无错误时为 null。错误码可能随新模型或策略扩展，调用方应对未列出的值按任务 state 做兜底处理。',
        'deadline': '任务总期限。',
        'created_at': '创建时间。',
        'updated_at': '最近更新时间。',
    },
    'AsyncConsumerOCRRequest': {
        'model': '已授权的标准 OCR 模型 PP-OCRv4 或其兼容逻辑名 ocr.default。',
        'image_url': '公开 HTTP(S) PNG/JPEG 地址，与 image_base64 恰好提供其一；不支持私网、鉴权下载及重定向。',
        'image_base64': '严格标准裸 base64 或 PNG/JPEG data URL；与 image_url 恰好提供其一。',
        'language': '可选语言提示，仅支持 null、auto、zh、en（提示语义，不强制过滤输出或切换模型）。',
        'return_boxes': '严格布尔值，默认 true；为 false 时结果文件的 outputs.lines 省略 box。',
        'request_id': '业务关联 ID，禁止控制字符；未提供 Idempotency-Key 和有效 X-Request-ID 时用作幂等键来源。',
        'max_attempts': max_attempts_note,
    },
    'OCRResult': {
        'text': '完整识别文字。',
        'lines': '逐行文字、置信度及原图像素坐标。',
        'elapsed_ms': '模型报告处理耗时（毫秒），不等于端到端时长。',
        'node': '上游报告的处理节点标识（已脱敏），客户端不应依赖其格式。',
    },
    'OCRLine': {
        'text': '识别文字。',
        'score': '0 至 1 置信度。',
        'box': '原图像素坐标点数组；return_boxes 为 false 时省略。',
    },
    'URLImage': {
        'image_url': '公开 HTTP(S) PNG/JPEG 地址，最长 4096 字符；受理前安全下载并保存。旧别名 url 仅作兼容，不可混用。',
    },
    'InlineImage': {
        'image_base64': '严格 PNG/JPEG 裸 base64 或 data URL；与 artifact_id / image_url 互斥。旧别名 data_url 仅作兼容，不可混用。',
    },
    'ImageReference': {
        'artifact_id': '预先上传的同 project 且未过期输入 artifact ID。',
    },
    'OCRInput': {
        'image': '单张图片：artifact_id、image_base64 或公开 image_url 三选一。',
    },
    'ApiError': {'error': '结构化错误。'},
    'ApiErrorDetail': {
        'timeout_phase': '超时阶段。connect 连接，first_output 首次输出，idle 输出停顿，total 总执行时限。',
        'code': '机器可读错误码，可能扩展。按接口、HTTP 状态码和错误码处理。同步推理遇到未知错误码时保留请求信息，避免自动重发。',
        'message': '错误说明，不作为程序分支依据。',
        'retryable': '服务端是否建议按当前接口的规则自动重试。false 表示不要自动重发。true 仍需核对 HTTP 状态、错误码、幂等要求和重试时限。',
        'request_id': '服务器生成的请求关联 ID，用于排查问题，不能用于去重。',
    },
}

notes['ModelDetail'] = {
    **notes['ListedModel'],
    'id': '标准对外模型 ID。即使使用兼容名查询，也请用此值填写推理请求的 model。',
    'input': '支持的输入类型。',
    'output_formats': '支持的输出格式。',
    'limits': '已确认的限制和默认值。省略的值不代表无限制。',
    'endpoints': '键为完整的 POST 路径。每个入口有独立的字段约束。',
    'task_result': '仅异步模型提供，说明如何查询成功任务的结果。',
}
notes['StreamingTimeouts'] = {
    'first_output_seconds': '从调用 GPUStack 起到首次非空正文的最长等待秒数。',
    'idle_seconds': '首次输出后允许连续没有新正文的秒数。心跳和空事件不会重新计时。',
}
notes['ModelEndpoint'] = {
    'streaming_timeouts': '仅 stream=true 生效，各阶段都受总执行时限约束。',
    'mode': 'sync 表示同步调用，async 表示提交异步任务。',
    'streaming': '是否支持 stream=true。默认不启用流式。',
    'required': '必填字段名。点号分隔嵌套的 JSON 属性。',
    'optional': '可调选项。缺省表示没有可调选项。',
    'exactly_one_of': '组内必须恰好提供一个有效值。',
    'at_most_one_of': '组内至多提供一个有效值。',
    'image_source': 'data_url 表示内嵌图片。',
    'image_roles': '允许包含图片的消息角色。',
    'idempotency_key_required': '是否必须提供 Idempotency-Key 请求头。',
    'fixed_task_timeout_seconds': '不可覆盖的总期限，单位为秒，含排队时间。',
    'default_task_timeout_seconds': '可用 timeout_seconds 覆盖的默认总期限，单位为秒，含排队时间。',
    'execution_timeout_seconds': '该入口单次推理的最长执行秒数。',
    'json_string_at': '需要再次按 JSON 解析的字符串位置，使用 JSON Pointer。',
}
notes['ModelLimits'] = {
    'context_window_tokens': '输入和输出合计可用的 token 数。无法确认时省略。',
    'max_output_tokens': '可申请的最大输出 token 数。',
    'default_output_tokens': '省略输出上限时的默认 token 数。',
    'max_request_bytes': '完整 JSON 请求体的字节上限，含 Base64 开销。',
    'image_types': '可接收的静态图片媒体类型。',
    'max_images': '每次请求的图片张数上限。',
    'max_total_image_bytes': '解码后所有图片的合计字节上限。',
    'max_pixels_per_image': '单张图片的像素上限，按宽乘高计算。',
    'execution_timeout_seconds': '同步推理或异步单次执行的最长秒数，流式分片不重置。',
}
notes['TaskResultLocation'] = {
    'path': 'GET 路径，用提交时返回的任务 id 替换 {ident}。',
    'result_pointer': '任务状态为 SUCCEEDED 时，按此 JSON Pointer 读取内联结果。',
}
notes['TaskResponse'] = {
    **notes['TaskView'],
    'status': '任务状态；HTTP 200 不代表任务成功。',
    'error': '任务失败或最近一次尝试的错误；没有任务错误时为 null。',
}
notes['TaskDetail'] = {
    **notes['TaskResponse'],
    'execution_state': '最近一次领取的后台活动状态；尚无派发记录时为 null，可随迟到回执更新。',
    'error': '任务失败、最近一次尝试或读取结果文件的错误。无对应错误时为 null。',
    'input_artifact': '输入文件生命周期摘要。没有关联输入文件时为 null。',
    'result_artifact': '结果文件生命周期摘要。没有关联结果文件时为 null。',
}
notes['TaskError'] = {
    'code': '任务或结果读取错误代码（如 INPUT_INVALID、DEADLINE_EXCEEDED、RESULT_EXPIRED、UNKNOWN_BACKEND_ACTIVITY、OUTPUT_INVALID）。错误码可能扩展，调用方应对未列出的错误码按任务 status 做兜底处理。',
    'message': '可读错误说明。',
}

for name, schema in S.items():
    schema.setdefault('description', name + '（与当前实现一致）')
    for prop, prop_schema in schema.get('properties', {}).items():
        prop_schema['description'] = notes.get(name, {}).get(prop, prop + ' 字段，约束见 schema。')

S['ApiErrorDetail']['properties']['code']['example'] = 'INPUT_INVALID'
S['ApiErrorDetail']['if'] = {'properties': {'code': {'const': 'SERVICE_UNAVAILABLE'}}}
S['ApiErrorDetail']['then'] = {'properties': {'retryable': {'const': False}}}
S['ApiErrorDetail']['properties'].update({
    'type': string('Responses 服务错误类别。401 为 authentication_error，403 为 permission_error，429 为 rate_limit_error，'
                   '其余 4xx 为 invalid_request_error，5xx 为 server_error。Chat 和通用错误路径可能省略此字段。'),
    'param': {'type': ['string', 'null'], 'description': 'Responses 服务错误关联的参数，无法定位时为 null。Chat 和通用错误路径可省略。'},
})
S['TaskError']['properties']['code']['example'] = 'DEADLINE_EXCEEDED'
S['TaskView']['properties']['error_code']['example'] = 'DEADLINE_EXCEEDED'

S['AsyncConsumerOCRRequest']['oneOf'] = [
    {'required': ['image_url'], 'properties': {'image_url': {'type': 'string'}, 'image_base64': {'type': 'null'}}},
    {'required': ['image_base64'], 'properties': {'image_base64': {'type': 'string'}, 'image_url': {'type': 'null'}}},
]
S['AsyncOCRRequest'] = S.pop('AsyncConsumerOCRRequest')
S['AsyncOCRRequest']['title'] = 'AsyncOCRRequest'
S['AsyncOCRRequest']['description'] = 'AsyncOCRRequest（与当前实现一致）'

S['TaskCreate']['properties']['input'] = ref('OCRInput')
S['TaskCreate']['properties']['parameters'] = {
    **ref('OCRParameters'),
    'default': {},
    'description': notes['TaskCreate']['parameters'],
}

S['ArtifactCreated'] = obj(
    {
        'id': string('生成的 artifact ID。', example='art_example'),
        'size': {'type': 'integer', 'minimum': 1, 'description': '文件字节数。'},
        'sha256': string('原始文件 SHA256。', pattern='^[a-f0-9]{64}$'),
    },
    ['id', 'size', 'sha256'],
)

S['OCRLine']['required'].remove('box')
S['OCRLine']['properties']['box']['description'] = '文字坐标，return_boxes 为 false 时省略。'

S['TaskResult'] = obj(
    {
        'outputs': ref('OCRResult'),
        'model_revision': string('执行版本。'),
        'attempt': {'type': 'integer', 'minimum': 1, 'description': '产出结果的尝试编号。'},
    },
    ['outputs', 'model_revision', 'attempt'],
)

S['TokenUsage'] = obj(
    {
        'status': {
            'type': 'string',
            'enum': ['available', 'unavailable'],
            'description': '仅完整有效的上游 token 报告为 available；unavailable 不表示免费或 0 token。',
        },
        'input_tokens': {'type': ['integer', 'null'], 'minimum': 0, 'description': '输入 token 数；不可用时为 null。'},
        'output_tokens': {'type': ['integer', 'null'], 'minimum': 0, 'description': '输出 token 数；不可用时为 null。'},
        'source': {
            'type': ['string', 'null'],
            'enum': ['upstream_reported', None],
            'description': '仅记录上游真实报告，不按字符、像素或 base64 估算。',
        },
        'reason': {
            'type': ['string', 'null'],
            'example': 'UPSTREAM_USAGE_ABSENT',
            'description': 'available 时为 null；已知不可用原因包括 UPSTREAM_USAGE_ABSENT、UPSTREAM_USAGE_INVALID。原因码可能扩展，调用方应以 status == "unavailable" 为准，对未列出的原因码做默认兜底。',
        },
    },
    ['status', 'input_tokens', 'output_tokens', 'source', 'reason'],
)

S['OCRUsage'] = obj(
    {
        'id': string('稳定的计量 ID，下游应按此去重。'),
        'status': {'const': 'final', 'description': '最终成功用量事实，不是收费交易状态。'},
        'source_type': {'type': 'string', 'enum': ['task', 'sync'], 'description': '异步任务或同步调用。'},
        'source_id': string('task 时为任务 ID；sync 时为本次同步调用的内部活动 ID（无同步请求去重）。'),
        'model': string(canonical_model_note),
        'revision': string('本次执行的服务版本。'),
        'successful_images': {'type': 'integer', 'const': 1, 'description': '成功处理的图片数（空文字结果仍可为成功）。'},
        'tokens': ref('TokenUsage'),
        'recorded_at': {'type': 'string', 'format': 'date-time', 'description': '收据构建时间（UTC）。'},
    },
    ['id', 'status', 'source_type', 'source_id', 'model', 'revision', 'successful_images', 'tokens', 'recorded_at'],
)

S['TextChatUsage'] = copy.deepcopy(S['OCRUsage'])
S['TextChatUsage']['properties'].pop('successful_images')
S['TextChatUsage']['required'].remove('successful_images')
S['TextChatUsage']['properties']['source_type'] = {'const': 'sync'}
S['TextChatUsage']['properties']['model'] = string('当前对外模型 ID。历史收据也按当前映射返回，执行版本见 revision。')
# Historical receipts can cover models outside the current public listing.
internal_keys = [key for key in (TEXT_KEY, *LISTED_VISION_KEYS) if external_model_id(key) != key]
if internal_keys:
    S['TextChatUsage']['properties']['model']['not'] = {'enum': internal_keys}
S['TextChatUsage']['description'] = f'{GENERATION_MODELS} 的 Chat 与 Responses 共用此同步收据。只计输入和输出 token，多图不另计张数。'
S['TextChatUsage']['additionalProperties'] = False

S['TaskResult']['properties']['metering'] = {
    **ref('OCRUsage'),
    'description': '最终成功用量收据；历史结果文件可能不包含此字段，可改查计量接口。',
}

S['ChatRequest'] = obj(
    {
        'model': string('已授权模型名，如 PP-OCRv4（兼容逻辑名 ocr.default）。', example='PP-OCRv4'),
        'stream': {'type': 'boolean', 'const': False, 'default': False, 'description': '仅支持非流式。'},
        'messages': {
            'type': 'array',
            'description': '当前受支持形式：user 消息包含单张 PNG/JPEG base64 data URL；其余结构由上游校验。',
            'items': obj(
                {
                    'role': string('消息角色。', example='user'),
                    'content': {
                        'type': 'array',
                        'items': obj(
                            {
                                'type': {'const': 'image_url'},
                                'image_url': obj(
                                    {'url': string('PNG/JPEG base64 data URL。', example='data:image/png;base64,...')},
                                    ['url'],
                                ),
                            },
                            ['type', 'image_url'],
                        ),
                    },
                },
                ['role', 'content'],
            ),
        },
    },
    ['model', 'messages'],
    additionalProperties=True,
)

text_chat = TextChatRequest.model_json_schema(ref_template='#/components/schemas/{model}')
S.update(text_chat.pop('$defs', {}))
S['TextChatRequest'] = text_chat
# Use disjoint model IDs so a plain text message or a single image selects exactly one variant.
S['ChatRequest']['properties']['model']['enum'] = ['PP-OCRv4', 'ocr.default']
text_chat['properties']['model'].update(enum=request_ids(TEXT_KEY), examples=[TEXT_MODEL])
vision_chat = VisionChatRequest.model_json_schema(ref_template='#/components/schemas/{model}')
S.update(vision_chat.pop('$defs'))
vision_chat['properties']['model'].update(enum=request_ids(*VISION_CHAT_MODELS), examples=LISTED_VISION_MODELS)
S['VisionChatRequest'] = vision_chat
text_chat['title'] = 'TextChatRequest'
text_chat['description'] = f'{TEXT_MODEL} 纯文本 Chat。至少包含一条 user 消息。默认输出普通文本，不接受 response_format。'
vision_chat['description'] = f'{VISION_NAMES} 文本或多图 Chat。至少包含一条 user 消息，图片只允许放在 user 消息中。'


def describe_fields(schema, **descriptions):
    for field, description in descriptions.items():
        schema['properties'][field]['description'] = description


def role_is(*roles):
    return {'required': ['role'], 'properties': {'role': {'enum': list(roles)}}}


# The connectors validate the combined count and decoded bytes across all messages.
for name, image_type, text_type, image_roles in (
    ('VisionMessage', 'image_url', 'TextPart', CHAT_IMAGE_ROLES),
    ('ResponseMessage', 'input_image', 'InputText', RESPONSE_IMAGE_ROLES),
):
    msg = S[name]
    text_roles = [role for role in msg['properties']['role']['enum'] if role not in image_roles]
    msg['if'] = role_is(*text_roles)
    msg['then'] = {'properties': {'content': {'items': ref(text_type)}}}
    parts = next(v for v in msg['properties']['content']['anyOf'] if v['type'] == 'array')
    parts.update(contains={'properties': {'type': {'const': image_type}}}, minContains=0, maxContains=MAX_INLINE_IMAGES)

for name, field in [('ChatImageURL', 'url'), ('InputImage', 'image_url')]:
    image_field = S[name]['properties'][field]
    image_field.update(
        pattern='^data:image/(jpeg|png);base64,[A-Za-z0-9+/]{4,}={0,2}$',
        description='内嵌静态 JPEG/PNG 的 Base64 data URL，媒体类型必须与文件一致。不支持远程地址或文件 ID。'
                    f'每次请求合计最多 60 张，每张宽 × 高最多 {VISION_CHAT_MAX_PIXELS:,} 像素。解码后文件总计最多 10 MiB，JSON 请求体默认最多 20 MiB。')
    describe_fields(S[name], detail='图片细节级别。可省略、传 null 或指定 auto。')

S['Message']['description'] = f'{TEXT_MODEL} Chat 文本消息。'
S['VisionMessage']['description'] = f'{VISION_NAMES} Chat 消息。system 和 assistant 仅接受文本。'
for name in ('Message', 'VisionMessage'):
    describe_fields(S[name], role='消息角色。Chat 支持 system、user 和 assistant。',
                    content='非空字符串或非空文本项数组。' if name == 'Message' else
                            '非空字符串或 1–128 个内容项。user 消息可混合 text 和 image_url，图片放在 image_url.url。')
S['InputImage']['description'] = f'{VISION_NAMES} Responses 图片项。image_url 直接填写字符串。'
describe_fields(S['InputImage'], type='图片项，固定为 input_image。')
S['InputText']['description'] = 'Responses 文本项。'
describe_fields(S['InputText'], type='文本项，固定为 input_text。', text='非空正文。')
S['ResponseMessage']['description'] = f'Responses 输入消息。{TEXT_MODEL} 只支持文本。'
describe_fields(S['ResponseMessage'], type='可省略，显式指定时使用 message。',
                role='支持 user、system、developer 和 assistant。system 和 developer 仅接受文本。',
                content=f'非空字符串或 1–128 个内容项。{VISION_NAMES} 的 user 和 assistant 消息可混合 input_text 和 input_image。')

# SchemaNode validates one object at a time. Its model validator rejects explicit null
# constraints, and check_schema walks these three child positions recursively.
node = SchemaNode.model_json_schema()
node.update(title='QwenSchemaNode', description=(
    f'{VISION_NAMES} 结构化输出支持的 JSON Schema 子集。每个节点都要声明单个 type，未列出的关键字均不支持。'
    '可选约束请直接省略。下限不得超过上限。MaaS 检查整份定义的大小（最多 64 KiB）、深度（最多 12 层）和节点数（最多 512）。'))
for key, prop in node['properties'].items():
    if 'anyOf' in prop:
        non_null, = [v for v in prop['anyOf'] if v.get('type') != 'null']
        node['properties'][key] = non_null
node_props = node['properties']
node_props['properties']['additionalProperties'] = ref('QwenSchemaNode')
node_props['items'] = ref('QwenSchemaNode')
node_props['prefixItems']['items'] = ref('QwenSchemaNode')
node_props['required'].update(uniqueItems=True, description='字段名不得重复，且必须在本节点的 properties 中声明。')
S['QwenSchemaNode'] = node
for name, location in [('SchemaSpec', 'response_format.json_schema'), ('SchemaFormat', 'text.format')]:
    fmt = S[name]
    fmt['description'] = f'{VISION_NAMES} 结构化输出配置，放在 {location}。'
    fmt['properties']['schema'] = {**ref('QwenSchemaNode'),
        'description': '输出结构定义。不要使用 $ref、$defs、pattern、format、const、oneOf、anyOf 或 allOf。'}
    describe_fields(fmt, name='名称由 1–64 个英文字母、数字、下划线或连字符组成。',
                    strict='是否要求严格匹配，默认 false。省略或传 false 时仍需遵守 MaaS 的 Schema 子集。',
                    description='可选的格式说明，最多 1,024 个字符。')
describe_fields(S['SchemaFormat'], type='固定为 json_schema。')

for name in ('TemplateOptions', 'ResponseTemplate'):
    S[name]['description'] = 'MaaS 扩展的聊天模板参数，默认关闭思考。'
    S[name]['properties']['enable_thinking'].update(const=False, description='仅支持 false，传 true 返回 422。')
for request in (text_chat, vision_chat, S['ResponsesRequest']):
    describe_fields(request, model='填写已授权的对外模型 ID，也可传内部 ID。响应统一返回当前对外 ID。',
                    temperature='采样温度，范围 0–2。越低越倾向选择高概率词。省略或传 null 时由上游决定。',
                    top_p='按累计概率筛选候选词，必须大于 0 且不超过 1。省略或传 null 时由上游决定。',
                    stream='默认 false，返回一个 JSON 对象。设为 true 时以 SSE 事件流返回。')
for request, budget in ((text_chat, f' 1–{TEXT_OUTPUT_TOKENS} 个 token'), (vision_chat, '正整数')):
    request['properties']['messages']['contains'] = role_is('user')
    request['properties']['max_tokens']['deprecated'] = True
    describe_fields(request,
        messages='按对话顺序提交，至少包含一条 user 消息。缺少 user 时 MaaS 返回 422。',
        max_completion_tokens=f'输出上限为{budget}。和 max_tokens 最多指定一个非空整数，均未指定时使用 512。',
        max_tokens='OpenAI 已弃用此名称，MaaS 仍兼容。新请求建议使用 max_completion_tokens，两者共用默认上限 512。',
        stream_options='仅 stream=true 时可传对象，只支持 include_usage。',
        chat_template_kwargs='MaaS 扩展。默认关闭思考，可省略或指定 enable_thinking=false。')
    request['allOf'] = [
        {'not': {'required': list(CHAT_TOKEN_LIMITS),
                 'properties': {key: {'type': 'integer'} for key in CHAT_TOKEN_LIMITS}}},
        {'if': {'required': ['stream_options'], 'properties': {'stream_options': {'type': 'object'}}},
         'then': {'required': ['stream'], 'properties': {'stream': {'const': True}}}},
    ]
# See results/qwen35-context-20261216. The adapter validates the requested cap.
# Only the engine knows the input length after applying the chat template.
TEXT_BUDGET = (
    f'{TEXT_MODEL} 的上下文上限为 2048 token。输入 token 数包含指令、历史消息和聊天模板。'
    '输入不足 2048 token 时，引擎自动按剩余空间调整，`有效输出上限 = min(请求上限, 2048 - 输入 token 数)`。'
    '模型可以提前结束。'
)
TEXT_LIMITS = (
    '- Chat 与 Responses 在每个就绪实例上共享 20 路并发。\n'
    f'- {TEXT_BUDGET}流式和非流式请求规则相同。\n'
    '- 请求的输出上限为 1–2048，默认 512。输入 1800 token 时，默认最多生成 248 token。'
    '输入 31 token 时，即使请求 2048，也最多生成 2017 token。\n'
    '- 请求的输出上限超过 2048 时，MaaS 返回 `422 SYNC_INPUT`。输入本身达到或超过 2048 token 时，'
    '已无生成空间，返回 `400 UPSTREAM_REJECTED`，请缩短输入。\n'
)
VISION_BUDGET = (
    f'`{VISION_CHAT_MODEL}` 每路上下文为 49,152 token，`{NVFP4_ID}` 为 33,792 token。MaaS 接受正整数，由引擎检查输入（含图片和消息模板）与申请的输出之和，另预留 8 个位置。超出时返回 400 UPSTREAM_REJECTED，请缩短输入或调低输出上限。'
)
VISION_LIMITS = (
    '- Chat 与 Responses 在每个就绪实例上共享 2 路并发。\n'
    f'- {VISION_BUDGET}\n'
    '- 输出上限默认为 512。申请 8,192 token 时，EDL 输入上限为 40,952，EDL-NVFP4 为 25,592。'
    '例如，若 60 张图连同文字和模板共占 24,884 token，EDL 最多可申请 24,260，EDL-NVFP4 最多可申请 8,900。图片张数相同，输入量也可能不同。\n'
)
for field in CHAT_TOKEN_LIMITS:
    text_chat['properties'][field]['description'] += TEXT_BUDGET
    vision_chat['properties'][field]['description'] += VISION_BUDGET
describe_fields(text_chat, min_tokens=f'仅 {TEXT_MODEL} Chat 支持。最少生成的 token 数，默认 0。超过请求上限（默认 512）返回 422 SYNC_INPUT。'
                '通过此校验后，若超过引擎根据剩余上下文调整的有效输出上限，则返回 400 UPSTREAM_REJECTED。')
text_chat['allOf'].append({
    'if': {'properties': {k: {'type': 'null'} for k in CHAT_TOKEN_LIMITS}},
    'then': {'properties': {'min_tokens': {'maximum': DEFAULT_OUTPUT_TOKENS}}},
})
SEED_DESCRIPTION = (
    '随机种子为 0–2147483647 的整数，省略或传 null 时不指定种子。固定种子可提高重复请求的输出一致性，但不保证逐字复现。'
)
VISION_SEED = f'仅 {VISION_NAMES} 支持。{SEED_DESCRIPTION}'
describe_fields(vision_chat, seed=VISION_SEED, response_format='默认普通文本。可选 text、json_object 或 json_schema。'
                '使用 json_object 时请在提示词中要求输出 JSON。结构定义放在 response_format.json_schema.schema。')

responses_request = S['ResponsesRequest']
responses_request['description'] = '无状态 Responses 请求。必须提供 model 和 input。'
responses_request['properties']['model']['enum'] = request_ids(TEXT_KEY, *LISTED_VISION_KEYS)
responses_request['properties']['store']['const'] = False
describe_fields(responses_request,
    input=f'非空字符串或 1–128 条消息。{TEXT_MODEL} 的消息数组必须包含 user 消息且仅接受文本。'
          f'{VISION_NAMES} 的消息数组可省略 user 消息，仅 user 和 assistant 消息可含图片，'
          '每次请求合计最多 60 张。违反角色限制时 MaaS 在派发前返回 422 SYNC_INPUT，param 为 input。',
    instructions='可选的非空指令字符串，用于指定本次回复的要求。',
    max_output_tokens='请求上限为正整数，默认 512。' + TEXT_BUDGET + VISION_BUDGET,
    store='仅允许 false（默认值），不保存响应，不支持按 ID 续聊。',
    text=f'默认普通文本。{TEXT_MODEL} 仅支持 text.format.type=text，{VISION_NAMES} 还支持 json_object 和 json_schema。',
    reasoning='默认关闭思考，仅支持 effort=none。不能与 chat_template_kwargs 同时传入对象，空对象也算已传入。',
    chat_template_kwargs='MaaS 扩展，仅支持 enable_thinking=false。不能与 reasoning 同时传入对象。',
    seed=VISION_SEED)
S['ResponseText']['description'] = 'Responses 输出格式配置。'
describe_fields(S['ResponseText'], format=f'普通文本使用 text。{VISION_NAMES} 如需生成 JSON 对象，传 {{"type":"json_object"}}。'
                '要求固定字段时使用 json_schema，结构定义放在 text.format.schema。')
describe_fields(S['JsonObjectFormat'], type='固定为 json_object。请在提示词中说明需要的 JSON 字段，完整生成后再解析。')
S['ResponseReasoning']['description'] = 'Responses 思考配置。'
S['ResponseReasoning']['properties']['effort'].update(enum=['none'], description='仅允许 none，默认关闭思考。')
responses_request['allOf'] = [
    {'not': {'required': ['reasoning', 'chat_template_kwargs'],
             'properties': {key: {'type': 'object'} for key in ('reasoning', 'chat_template_kwargs')}}},
    {'if': {'properties': {'model': {'enum': request_ids(TEXT_KEY)}}},
     'then': {'properties': {
         'max_output_tokens': {'maximum': TEXT_OUTPUT_TOKENS}, 'seed': {'type': 'null'},
         'text': {'properties': {'format': {'properties': {'type': {'const': 'text'}}}}},
         'input': {'contains': role_is('user'), 'items': {'properties': {'content': {'items': ref('InputText')}}}},
     }}},
]


# Responses output is more permissive than the request, especially for nullable
# fields and engine-specific metadata. Keep the two sets of schemas separate.
def response_count(description):
    return {'type': 'integer', 'minimum': 0, 'description': description}


def turn_counts(description):
    return {'type': 'array', 'items': {'type': 'integer', 'minimum': 0}, 'description': description}


S['ResponseInputTokensDetails'] = obj({
    'cached_tokens': response_count('复用缓存的输入 token 数，已计入 input_tokens。'),
    'cache_write_tokens': response_count(f'写入缓存的输入 token 数。{TEXT_MODEL} 可返回，{VISION_NAMES} 可省略。'),
    'input_tokens_per_turn': turn_counts(f'{TEXT_MODEL} 按轮次报告的输入 token 数，可为空数组。'),
    'cached_tokens_per_turn': turn_counts(f'{TEXT_MODEL} 按轮次报告的缓存命中 token 数。'),
}, additionalProperties=True)
S['ResponseOutputTokensDetails'] = obj({
    'reasoning_tokens': response_count('思考 token 数，已计入 output_tokens。仅支持关闭思考。'),
    'tool_output_tokens': response_count(f'{TEXT_MODEL} 的工具输出计数。当前接口不支持工具调用。'),
    'output_tokens_per_turn': turn_counts(f'{TEXT_MODEL} 按轮次报告的输出 token 数，可为空数组。'),
    'tool_output_tokens_per_turn': turn_counts(f'{TEXT_MODEL} 按轮次报告的工具输出 token 数。'),
}, additionalProperties=True)
S['ResponseUsage'] = obj({
    'input_tokens': response_count('总输入 token 数，包含图片和缓存命中部分。'),
    'input_tokens_details': ref('ResponseInputTokensDetails'),
    'output_tokens': response_count('总输出 token 数。'),
    'output_tokens_details': ref('ResponseOutputTokensDetails'),
    'total_tokens': response_count('input_tokens 与 output_tokens 之和。明细无需重复相加。'),
}, additionalProperties=True,
    description='MaaS 保留上游返回的用量字段，所有字段均可省略。缺少 input_tokens 或 output_tokens 时，'
                '生成结果仍可返回，收据的 tokens.status 为 unavailable。')

S['ResponseOutputText'] = obj({
    'type': {'const': 'output_text'},
    'text': string(f'生成正文。{VISION_NAMES} 使用 JSON Schema 时仍为字符串，仅在 completed 后解析拼接的 JSON。'),
    'annotations': {'type': 'array', 'items': {'type': 'object'}, 'description': '正文注释，通常为空数组。'},
    'logprobs': {'type': ['array', 'null'], 'items': {'type': 'object'},
                 'description': f'逐 token 对数概率。{TEXT_MODEL} 可返回 null，{VISION_NAMES} 可返回空数组。'},
}, additionalProperties=True)


def response_item(kind, schema):
    """Allow unknown item types without letting invalid known items bypass validation."""
    return {'oneOf': [
        ref(schema),
        obj({'type': {'type': 'string', 'not': {'const': kind}}}, ['type'], additionalProperties=True,
            description='其他上游扩展项，提取正文时跳过。'),
    ]}


S['ResponseOutputMessage'] = obj({
    'id': string('上游消息标识。'),
    'type': {'const': 'message'},
    'role': {'const': 'assistant'},
    'status': {'enum': ['in_progress', 'completed', 'incomplete'], 'description': '当前消息的生成状态。'},
    'phase': {'type': ['string', 'null'], 'description': f'上游报告的消息阶段，{TEXT_MODEL} 可返回 null。'},
    'content': {'type': 'array', 'items': response_item('output_text', 'ResponseOutputText')},
}, additionalProperties=True)
S['ResponseIncompleteDetails'] = obj({
    'reason': string('未完成原因。max_output_tokens 表示已达输出上限，正文可能被截断。'),
}, additionalProperties=True)
S['ResponseError'] = obj({
    'code': {'const': 'server_error'},
    'message': {'const': 'Inference failed'},
}, ['code', 'message'], additionalProperties=True,
    description='HTTP 200 且 status=failed 时，MaaS 统一返回此错误，隐藏上游错误详情。')
S['ResponseReasoningConfig'] = obj({
    'effort': {'type': ['string', 'null'], 'description': f'{TEXT_MODEL} 可返回 none，{VISION_NAMES} 可返回 null。仅支持关闭思考。'},
    'summary': {'type': ['string', 'null'], 'description': '上游报告的思考摘要配置。'},
}, additionalProperties=True)
S['ResponseTextConfig'] = obj({
    'format': obj({
        'type': {'enum': ['text', 'json_object', 'json_schema']},
        'name': {'type': 'string'},
        'schema': {'type': 'object', 'description': f'{VISION_NAMES} 回显的 JSON Schema。'},
        'strict': {'type': 'boolean'},
    }, additionalProperties=True),
}, additionalProperties=True, description='输出格式配置。正文位于 output 中。')

S['ModelResponse'] = obj({
    'id': string('上游生成结果标识。查询成功收据请使用响应头 X-Usage-ID。', minLength=1),
    'object': {'const': 'response'},
    'created_at': {'type': 'number', 'description': '创建时间（Unix 秒）。'},
    'completed_at': {'type': ['number', 'null'], 'description': f'完成时间（Unix 秒）。{VISION_NAMES} 完成时可返回。'},
    'model': string('当前对外模型 ID。', enum=[TEXT_MODEL, *LISTED_VISION_MODELS]),
    'status': {'enum': ['completed', 'incomplete', 'failed'],
               'description': 'completed 和因 max_output_tokens 截断的 incomplete 均产生成功收据。只有 completed 表示生成完整结束。'},
    'incomplete_details': {'anyOf': [ref('ResponseIncompleteDetails'), {'type': 'null'}]},
    'error': {'type': ['object', 'null'],
              'description': f'失败时必填。正常完成时 {TEXT_MODEL} 可省略，{VISION_NAMES} 可返回 null。'},
    'output': {'type': 'array', 'items': response_item('message', 'ResponseOutputMessage'),
               'description': '依次拼接各 message 的 content 中所有 output_text 项的 text。SDK 的 output_text 是便捷属性。'},
    'usage': {'anyOf': [ref('ResponseUsage'), {'type': 'null'}],
              'description': '可省略或为 null，缺失不代表零消耗。成功收据按输入和输出计数生成。'
                             '上游漏报总量或明细时，仍可使用有效的输入和输出计数。缺少用量、输入输出计数无效'
                             '或上报总量不符时，收据的 tokens.status 为 unavailable。'},
    'reasoning': {'anyOf': [ref('ResponseReasoningConfig'), {'type': 'null'}]},
    'text': {'anyOf': [ref('ResponseTextConfig'), {'type': 'null'}]},
    'instructions': {'type': ['string', 'null']},
    'max_output_tokens': {'type': ['integer', 'null'],
                          'description': f'{TEXT_MODEL} 可回显引擎调整后的有效输出上限，可能小于请求值。实际输出量见 usage.output_tokens。'},
    'temperature': {'type': ['number', 'null']},
    'top_p': {'type': ['number', 'null']},
    'top_logprobs': {'type': ['integer', 'null']},
    'presence_penalty': {'type': ['number', 'null']},
    'frequency_penalty': {'type': ['number', 'null']},
    'background': {'type': 'boolean'},
    'store': {'type': 'boolean'},
    'metadata': {'type': ['object', 'null']},
    'previous_response_id': {'type': ['string', 'null']},
    'parallel_tool_calls': {'type': 'boolean', 'description': '上游兼容字段。即使为 true，MaaS 也未开放工具调用。'},
    'tools': {'type': 'array', 'items': {'type': 'object'}},
    'tool_choice': {'type': ['string', 'object']},
    'max_tool_calls': {'type': ['integer', 'null']},
    'truncation': {'type': ['string', 'null']},
    'service_tier': {'type': ['string', 'null']},
    'user': {'type': ['string', 'null']},
    'prompt': {'type': ['object', 'null']},
    'prompt_cache_key': {'type': ['string', 'null']},
    'prompt_cache_options': {'type': ['object', 'null']},
    'prompt_cache_retention': {'type': ['string', 'null']},
    'safety_identifier': {'type': ['string', 'null']},
}, ['id', 'object', 'model', 'status', 'output'], additionalProperties=True,
    description='非流式响应及流式终态。状态为 completed 时，至少一条 message 的 content 包含 output_text，'
                '其 text 为字符串。其他输出项可能缺少字段。非流式成功收据可用 X-Usage-ID 查询。',
    allOf=[
        {'if': {'properties': {'status': {'const': 'completed'}}},
         'then': {'properties': {'output': {'contains': {
             'type': 'object', 'required': ['type', 'content'],
             'properties': {'type': {'const': 'message'}, 'content': {'type': 'array', 'contains': {
                 **ref('ResponseOutputText'), 'required': ['type', 'text'],
             }}},
         }}}}},
        {'if': {'properties': {'status': {'const': 'failed'}}},
         'then': {'required': ['error'], 'properties': {'error': ref('ResponseError')}}},
    ])

S['ChatCompletionMessage'] = obj({
    'role': {'const': 'assistant'},
    'content': {
        'type': ['string', 'null'],
        'description': f'普通文本为字符串。{VISION_NAMES} 使用 json_object 或 json_schema 时，正文为 JSON 字符串。'
                       '仅在 finish_reason=stop 且正文非空时解析，length 表示内容可能被截断。',
    },
    'refusal': {'type': ['string', 'null'], 'description': '拒绝回答时的说明。'},
    'audio': {'type': ['object', 'null'], 'description': '上游兼容字段，当前不提供音频输出。'},
    'function_call': {'type': ['object', 'null'], 'deprecated': True,
                      'description': '旧版兼容字段，当前不支持函数调用。'},
}, ['role'], additionalProperties=True,
    anyOf=[{'required': [field], 'properties': {field: {'type': 'string'}}}
           for field in ('content', 'reasoning', 'reasoning_content')])

S['ChatChoice'] = obj({
    'index': {'type': 'integer', 'minimum': 0, 'description': '结果在 choices 数组中的序号，从 0 开始。'},
    'message': ref('ChatCompletionMessage'),
    'finish_reason': string('stop 表示正常结束，length 表示达到生成长度上限。', enum=['stop', 'length']),
    'logprobs': {'type': ['object', 'null'], 'description': f'生成 token 的对数概率信息。{TEXT_MODEL} 可返回 null，{VISION_NAMES} 可省略此字段。'},
}, ['message', 'finish_reason'], additionalProperties=True)

S['ChatCompletionUsage'] = obj({
    'prompt_tokens': {'type': 'integer', 'minimum': 0, 'description': '输入 token 数，含图片输入。'},
    'completion_tokens': {'type': 'integer', 'minimum': 0, 'description': '输出 token 数。'},
    'total_tokens': {'type': 'integer', 'minimum': 0, 'description': '输入与输出 token 数之和。'},
    'prompt_tokens_details': obj({
        'cached_tokens': {'type': 'integer', 'minimum': 0, 'description': '缓存命中的 token 数，已计入 prompt_tokens。'},
    }),
    'completion_tokens_details': obj({
        'reasoning_tokens': {'type': 'integer', 'minimum': 0, 'description': '思考 token 数，已计入 completion_tokens。'},
    }),
}, description='MaaS 保留上游返回的用量字段，所有字段均可省略。缺少 prompt_tokens 或 completion_tokens 时，'
               '生成结果仍可返回，收据的 tokens.status 为 unavailable。')

S['ChatCompletionTimings'] = obj({
    name: {'type': kind, 'description': description}
    for name, kind, description in (
        ('cache_n', 'integer', '缓存命中的 token 数。'),
        ('prompt_n', 'integer', '处理的输入 token 数。'),
        ('prompt_ms', 'number', '输入处理耗时（毫秒）。'),
        ('prompt_per_token_ms', 'number', '每个输入 token 的平均处理耗时（毫秒）。'),
        ('prompt_per_second', 'number', '每秒处理的输入 token 数。'),
        ('predicted_n', 'integer', '生成的 token 数。'),
        ('predicted_ms', 'number', '生成耗时（毫秒）。'),
        ('predicted_per_token_ms', 'number', '每个输出 token 的平均生成耗时（毫秒）。'),
        ('predicted_per_second', 'number', '每秒生成的 token 数。'),
        ('decode_windows', 'integer', '解码窗口数量。'),
        ('decode_window_tokens', 'integer', '解码窗口内的 token 数。'),
        ('draft_n', 'integer', '推理引擎提出的候选 token 数。'),
        ('draft_n_accepted', 'integer', '模型接受的候选 token 数。'),
    )
}, additionalProperties=True, description=f'{VISION_NAMES} 推理引擎的可选性能统计，字段随引擎和版本变化。'
                                          '仅供性能分析，不用于计费，也不代表端到端请求耗时。')

chat_models = [TEXT_MODEL, *LISTED_VISION_MODELS]
S['ChatResponse'] = obj({
    'id': string('本次生成的唯一标识。'),
    'object': {'const': 'chat.completion'},
    'created': {'type': 'integer', 'description': '生成响应的创建时间（Unix 秒）。'},
    'model': string('当前对外模型 ID。', enum=chat_models),
    'choices': {'type': 'array', 'minItems': 1, 'maxItems': 1, 'items': ref('ChatChoice')},
    'usage': {'anyOf': [ref('ChatCompletionUsage'), {'type': 'null'}]},
    'service_tier': {'type': ['string', 'null'], 'description': '上游报告的服务等级。'},
    'system_fingerprint': string('上游推理后端配置的指纹。', deprecated=True),
    'timings': ref('ChatCompletionTimings'),
}, ['object', 'model', 'choices'], additionalProperties=True,
    description=f'{GENERATION_MODELS} 的非流式 Chat 成功响应。id、created 和 choices[0].index 可省略。MaaS 保留上游扩展字段。'
                '如果上游只返回 reasoning 或 reasoning_content，message.content 可能缺失或为 null。'
                '读取正文前请检查 content，核对收据请使用响应头 X-Usage-ID。')

S['StreamOptions']['properties']['include_usage']['description'] = (
    '仅当 stream=true 时可用。设为 true 且上游提供用量时，MaaS 在 [DONE] 前发送一条 choices 为空数组的用量分片。'
    '省略或设为 false 时不发送该分片。此选项不影响 MaaS 计量。')
stream_metrics = obj({
    'time_to_first_token_ms': {'type': 'number', 'description': '首个 token 返回耗时（毫秒）。'},
    'time_per_output_token_ms': {'type': 'number', 'description': '每个输出 token 的平均耗时（毫秒）。'},
    'tokens_per_second': {'type': 'number', 'description': '每秒输出的 token 数。'},
})
S['ChatStreamUsage'] = {
    'description': '整次请求的累计用量。以下三个可选性能指标由上游统计，口径可能与 timings 不同，不代表客户端端到端耗时。',
    'allOf': [ref('ChatCompletionUsage'), stream_metrics],
}
S['ResponseStreamUsage'] = {
    'description': '终态事件中的累计用量。三个可选性能指标来自上游，允许小数和零值，不代表客户端端到端耗时，也不参与计量。',
    'allOf': [ref('ResponseUsage'), stream_metrics],
}

# Non-terminal events only validate a non-null response's id and set its model.
S['ResponseInProgressSnapshot'] = obj({
    **S['ModelResponse']['properties'],
    'id': string('本次响应的标识，在同一条流中保持不变。', minLength=1),
    'status': {'const': 'in_progress'},
}, ['id', 'model'], additionalProperties=True,
    description='非终态事件中的可选快照。快照非空时 MaaS 校验 id 并写入 model。最终结果以终态为准。')

response_events = {}
event_sequence = {'type': 'integer', 'minimum': 0, 'description': '上游可选的事件序号。MaaS 不补齐序号。'}


def response_event(schema_name, kind, description, *, terminal=False, **fields):
    """Only terminal events pass through response_output before forwarding."""
    properties = {'type': {'const': kind}, 'sequence_number': event_sequence, **fields}
    required = ['type', 'response'] if terminal else ['type']
    S[schema_name] = obj(properties, required=required, description=description, additionalProperties=True)
    response_events[kind] = ref(schema_name)


snapshot = {'anyOf': [ref('ResponseInProgressSnapshot'), {'type': 'null'}]}
response_event('ResponseCreatedEvent', 'response.created', '响应已创建。', response=snapshot)
response_event('ResponseInProgressEvent', 'response.in_progress', '正在生成。', response=snapshot)
output_index = {'type': 'integer', 'minimum': 0, 'description': '输出项在 response.output 中的索引。'}
part_location = {
    'item_id': string('所属输出消息的 id。'),
    'output_index': output_index,
    'content_index': {'type': 'integer', 'minimum': 0, 'description': '内容项在消息 content 中的索引。'},
}
event_logprobs = {'type': 'array', 'items': {'type': 'object'}, 'description': '逐 token 对数概率，可为空数组。'}
response_event('ResponseOutputItemAddedEvent', 'response.output_item.added', '新增输出消息，content 可以为空数组。',
               output_index=output_index, item=ref('ResponseOutputMessage'))
response_event('ResponseContentPartAddedEvent', 'response.content_part.added', '新增正文内容项。',
               **part_location, part=ref('ResponseOutputText'))
response_event('ResponseTextDeltaEvent', 'response.output_text.delta', '按消息和内容索引分别拼接增量。',
               **part_location, delta=string('本次新增的正文。'), logprobs=event_logprobs)
response_event('ResponseTextDoneEvent', 'response.output_text.done', '当前文本结束，整个响应仍可能截断。',
               **part_location, text=string('当前内容项的完整文本，勿重复追加。'), logprobs=event_logprobs)
response_event('ResponseContentPartDoneEvent', 'response.content_part.done', '当前内容项结束。',
               **part_location, part=ref('ResponseOutputText'))
response_event('ResponseOutputItemDoneEvent', 'response.output_item.done', '当前输出消息结束。',
               output_index=output_index, item=ref('ResponseOutputMessage'))
for status, description in (
    ('completed', '生成成功。MaaS 在发送此事件前写入成功收据。'),
    ('incomplete', '正文可能被截断。仅当 response.incomplete_details.reason 为 max_output_tokens 时，在发送此事件前写入一笔成功收据。'),
    ('failed', '上游已确认生成失败。检查 response.error，不产生成功收据。'),
):
    response_event('Response' + status.title() + 'Event', 'response.' + status, description, terminal=True, response={
        'description': '终态响应。流式请求不返回 X-Usage-ID，可按调用方请求号核查或按模型和时间查询收据列表。',
        'allOf': [ref('ModelResponse'), {'properties': {
            'status': {'const': status},
            'usage': {'anyOf': [ref('ResponseStreamUsage'), {'type': 'null'}]},
        }}],
    })

S['ResponseStreamErrorEvent'] = obj({
    'timeout_phase': S['ApiErrorDetail']['properties']['timeout_phase'],
    'type': {'const': 'error'},
    'code': string('MaaS 错误码，例如 UNKNOWN_BACKEND_ACTIVITY 或 OUTPUT_INVALID。'),
    'message': string('错误说明。'),
    'param': {'type': ['string', 'null']},
    'request_id': string('保留此请求标识用于排查。'),
    'sequence_number': event_sequence,
}, ['type', 'code', 'message', 'param', 'request_id'], additionalProperties=True,
    description='开流后 MaaS 无法确认终态。此事件可省略序号。请核对收据，避免自动重发。')
S['ResponseStreamEvent'] = {
    'description': '每条 SSE 事件的 data 对象。非终态 response.* 事件只保证 type。终态还保证 response 对象。',
    # responses_stream checks the same identity even on extension events with a response.
    'properties': {'response': {
        'type': ['object', 'null'], 'required': ['id', 'model'],
        'properties': {'id': {'type': 'string', 'minLength': 1}, 'model': S['ModelResponse']['properties']['model']},
    }},
    'oneOf': [
        *response_events.values(), ref('ResponseStreamErrorEvent'),
        obj({'type': {'type': 'string', 'pattern': r'^response\.[a-z0-9_.]+$', 'not': {'enum': list(response_events)}}},
            ['type'], additionalProperties=True, description='其他上游扩展事件，可跳过并继续等待终态。'),
    ],
}
S['ChatChunkDelta'] = obj({
    'role': {'const': 'assistant', 'description': '通常只在首个分片中出现。'},
    'content': {'type': ['string', 'null'], 'description': '本次新增的正文。按顺序拼接非空字符串，结束分片也可能携带正文。'},
    'refusal': {'type': ['string', 'null'], 'description': '本次新增的拒绝说明。'},
}, description='单次增量，允许空对象。', additionalProperties=True)
S['ChatChunkChoice'] = obj({
    'index': {'type': 'integer', 'minimum': 0, 'description': '上游可选的结果序号。读取首项时直接使用 choices[0]。'},
    'delta': ref('ChatChunkDelta'),
    'finish_reason': {'type': ['string', 'null'], 'enum': ['stop', 'length', None],
                      'description': '省略或 null 表示仍在生成。stop 表示正常结束，length 表示达到长度上限，正文可能被截断。'},
    'logprobs': {'type': ['object', 'null'], 'description': f'对数概率信息。{TEXT_MODEL} 可返回 null，{VISION_NAMES} 可省略。'},
}, ['delta'], additionalProperties=True)
S['ChatCompletionChunk'] = obj({
    'id': string('上游生成标识，可省略。不同分片的非空字符串 ID 冲突时仍透传，收据的 token 计数标记为不可用。'),
    'object': {'const': 'chat.completion.chunk'},
    'created': {'type': 'integer', 'description': '上游报告的创建时间（Unix 秒），可省略。'},
    'model': string('当前对外模型 ID。', enum=chat_models),
    'choices': {'type': 'array', 'maxItems': 1, 'items': ref('ChatChunkChoice'),
                'description': '生成分片只有一项，用量分片为空数组。先检查数组长度再读取第一项。'},
    'usage': {'anyOf': [ref('ChatStreamUsage'), {'type': 'null'}],
              'description': '生成分片可携带上游用量。choices 为空数组时必须有 usage 键，值可能为 null 或只有部分字段。'},
    'timings': {**ref('ChatCompletionTimings'), 'description': f'{VISION_NAMES} 可在生成结束分片顶层返回，与 include_usage 无关。'},
    'service_tier': {'type': ['string', 'null'], 'description': '上游报告的服务等级。'},
    'system_fingerprint': string('上游推理后端配置的指纹。', deprecated=True),
}, ['object', 'model', 'choices'], additionalProperties=True,
    description='MaaS 校验 object 和 choices，并写入对外模型 ID。id、created 和 choices[0].index 均可能缺失。')
S['ChatCompletionChunk'].update({
    'if': {'properties': {'choices': {'maxItems': 0}}},
    'then': {'required': ['usage']},
})
S['ChatStreamError'] = obj({
    'error': {**ref('ApiErrorDetail'), 'properties': {'retryable': {'const': False}}},
}, ['error'], description='HTTP 200 已发出后流内报告的错误。保留 request_id 核对请求，勿自动重发。')

# Keep the historical OCR shape without letting it accept malformed Qwen responses.
S['OCRChatResponse'] = obj(
    {
        'model': {'not': {'enum': request_ids(TEXT_KEY, *VISION_CHAT_MODELS)}},
        'choices': {
            'type': 'array',
            'description': '上游 Chat 响应；通常读取首个 choice。',
            'items': obj(
                {
                    'message': obj(
                        {
                            'content': {'type': ['string', 'null'], 'description': 'PP-OCRv4 返回 JSON 编码的 OCRResult 字符串。'},
                            'role': string('通常为 assistant。'),
                        },
                    )
                },
            ),
        }
    },
    additionalProperties=True,
    description='同步 OCR 透传上游 JSON。HTTP 200 不保证存在 choices、message 或 content。'
                '确认首项正文是字符串后再解析 OCR 结果。',
)

# Keep the component in its existing position in the published files.
S['TaskDetail'] = S.pop('TaskDetail')
S['TaskDetail']['description'] = '任务详情（与当前实现一致）'
S['TaskDetail']['properties']['result'] = {'oneOf': [ref('OCRResult'), {'type': 'null'}]}

HEADERS = {
    'XRequestId': {
        'description': '服务器独立生成的排障 ID。按请求号查用量时使用调用方发出的值。入口直接返回错误或应用发生未捕获异常时可能缺失。',
        'schema': {'type': 'string'},
    },
    'Location': {
        'description': '任务查询相对路径。',
        'schema': {'type': 'string'},
    },
    'CacheControlNoStore': {
        'description': '禁止缓存响应内容。',
        'schema': {'const': 'no-store'},
    },
    'ContentDispositionAttachment': {
        'description': '附件下载响应头。',
        'schema': {'const': 'attachment'},
    },
    'XUsageId': {
        'description': '非流式 Responses 正常完成或因 max_output_tokens 截断时，以及非流式 Chat（含单图 OCR）成功时，'
                       '通过此 ID 调用 GET /maas/v1/usages/{ident} 查询收据。流式响应不返回此头，可按调用方请求号核查或查询同步收据列表。',
        'schema': {'type': 'string'},
    },
}

PARAMETERS = {
    'TaskIdent': {
        'name': 'ident',
        'in': 'path',
        'required': True,
        'description': '同 project 的任务 ID。',
        'schema': {'type': 'string'},
    },
    'ArtifactIdent': {
        'name': 'ident',
        'in': 'path',
        'required': True,
        'description': '同 project 的文件 ID。',
        'schema': {'type': 'string'},
    },
    'UsageIdent': {
        'name': 'ident',
        'in': 'path',
        'required': True,
        'description': 'usage_ 开头的计量 ID（不是 artifact ID）。',
        'schema': {'type': 'string'},
    },
    'IdempotencyKeyRequired': {
        'name': 'Idempotency-Key',
        'in': 'header',
        'required': True,
        'description': (
            'project 范围持久幂等键。示例值仅作演示：每次新业务操作应生成新 UUID 并保存，'
            '重试同一操作须沿用原键与原请求体。同键同内容返回已有任务；同键不同内容返回 409。'
            '不得换键重做完成状态不明的推理。'
        ),
        'schema': {'type': 'string', 'minLength': 1, 'maxLength': 128},
        'example': 'ocr-550e8400-e29b-41d4-a716-446655440000',
    },
    'IdempotencyKeyOptional': {
        'name': 'Idempotency-Key',
        'in': 'header',
        'required': False,
        'description': '可选。优先于 X-Request-ID 与请求体 request_id。',
        'schema': {'type': 'string', 'minLength': 1, 'maxLength': 128},
        'example': 'ocr-550e8400-e29b-41d4-a716-446655440000',
    },
    'XRequestIdHeader': {
        'name': 'X-Request-ID',
        'in': 'header',
        'required': False,
        'description': '省略 Idempotency-Key 时优先使用此 ID；重试须复用同一 ID。',
        'schema': {'type': 'string'},
    },
    'SyncRequestId': {
        'name': 'X-Request-ID',
        'in': 'header',
        'required': False,
        'description': (
            '调用方在发送前生成并保存的可选请求号，供 GET /maas/v1/usage-requests/{request_id} 查询。'
            f'只关联一个头值，去掉首尾空格和水平制表符后须完整匹配 `{REQUEST_ID.pattern}`，区分大小写。'
            '未传、多值或格式不符仍正常推理和计量。同号不去重。请逐次生成随机号，禁止写入凭据、用户信息或订单明文，查询路径可能被代理记录。'
        ),
        'schema': {'type': 'string'},
    },
    'UsageRequestId': {
        'name': 'request_id',
        'in': 'path',
        'required': True,
        'description': '同步推理时调用方发出的 X-Request-ID，去掉首尾空格和水平制表符，保留大小写。请勿使用服务端响应头或包含敏感信息的值。',
        'schema': {'type': 'string', 'pattern': f'^{REQUEST_ID.pattern}$', 'minLength': 1, 'maxLength': 128},
        'example': '8ac274cde1524bf7ab296801b57d02f6',
    },
    'UsageType': {
        'name': 'usage_type',
        'in': 'query',
        'required': False,
        'description': (
            '仅用于任务详情 GET /maas/v1/tasks/{ident} 的可选计量维度筛选：images 返回单图成功图片数；'
            'tokens 仅在可核验上游用量可用时返回。'
            '单位不匹配或 token 不可用时返回 422/USAGE_TYPE_UNSUPPORTED。'
            '省略时返回完整最终收据（尚无最终收据时 usage 为 null）。'
        ),
        'schema': {'type': 'string', 'enum': USAGE_TYPES},
        'examples': {unit: {'value': unit} for unit in USAGE_TYPES},
    },
    'UsageStartTime': {
        'name': 'start_time',
        'in': 'query',
        'required': False,
        'description': '入账时间（created_at）下界（含，created_at >= start_time），须为带时区偏移的 ISO-8601 时间（如 2026-12-08T00:00:00Z）。',
        'schema': {'type': 'string', 'format': 'date-time'},
        'example': '2026-11-02T00:00:00Z',
    },
    'UsageEndTime': {
        'name': 'end_time',
        'in': 'query',
        'required': False,
        'description': '入账时间（created_at）上界（不含，created_at < end_time），须为带时区偏移的 ISO-8601 时间；若同时提供 start_time，须满足 start_time < end_time。',
        'schema': {'type': 'string', 'format': 'date-time'},
        'example': '2026-11-03T00:00:00Z',
    },
    'UsageSourceType': {
        'name': 'source_type',
        'in': 'query',
        'required': False,
        'description': '按计量来源筛选：task（异步任务）或 sync（同步调用）。',
        'schema': {'type': 'string', 'enum': ['task', 'sync']},
    },
    'UsageModel': {
        'name': 'model',
        'in': 'query',
        'required': False,
        'description': '按模型筛选。可传对外模型名（如 PP-OCRv4）或规范逻辑名（如 ocr.default）。',
        'schema': {'type': 'string', 'minLength': 1, 'maxLength': 128},
        'example': 'PP-OCRv4',
    },
    'UsageLimit': {
        'name': 'limit',
        'in': 'query',
        'required': False,
        'description': '每页返回记录数，范围 1–500，默认 100。',
        'schema': {'type': 'integer', 'minimum': 1, 'maximum': 500, 'default': 100},
    },
    'UsageCursor': {
        'name': 'cursor',
        'in': 'query',
        'required': False,
        'description': '上一页响应返回的不透明游标；翻页时须保持原过滤条件不变并原样回传。',
        'schema': {'type': 'string', 'minLength': 1, 'maxLength': 512},
    },
    'IncludeResult': {
        'name': 'include_result',
        'in': 'query',
        'required': False,
        'description': '默认 true。为 false 时跳过结果文件读取和校验，result 固定为 null；任务状态、用量和结果文件 ID 仍可查询。',
        'schema': {'type': 'boolean', 'default': True},
    },
}

ERROR_RESPONSES = {
    'BadRequest': ('400', '请求无效。'),
    'BadRequestIdempotency': ('400', '请求无效或缺少 Idempotency-Key（IDEMPOTENCY_REQUIRED）。'),
    'Unauthorized': ('401', '缺少或未登记的 Bearer 凭据。'),
    'Forbidden': ('403', '凭据已撤销、模型无权限或上游拒绝。'),
    'NotFound': ('404', '资源不存在、跨 project 不可见，或模型未登记。'),
    'NotFoundUsage': ('404', 'USAGE_NOT_AVAILABLE：当前 project 下不存在该计量 ID 对应的最终收据，或跨 project 不可见。'),
    'NotFoundTaskUsage': ('404', 'NOT_FOUND：任务不存在或跨 project 不可见；USAGE_NOT_AVAILABLE：任务存在但尚无最终收据（排队中、执行中、失败、已取消或历史旧任务）。'),
    'RequestTimeout': ('408', '图片下载或输入准备超时。'),
    'ConflictIdempotency': ('409', 'IDEMPOTENCY_CONFLICT：同键不同内容；或 IDEMPOTENCY_IN_PROGRESS：同键正在下载准备，请稍后使用原键及原请求体重试。'),
    'Gone': ('410', '文件已过期或被清理（RESULT_EXPIRED）。'),
    'PayloadTooLarge': ('413', '请求体、文件或像素超限；代理层可能返回 HTML。'),
    'UnsupportedMediaType': ('415', '不支持的媒体类型。'),
    'UnprocessableEntity': ('422', '请求 schema、图片、模型参数或上游校验不通过。'),
    'UnprocessableEntityUsageList': ('422', '时间格式无效或缺少时区、start_time >= end_time、source_type/model/limit 非法、cursor 无效或与当前过滤条件不匹配，或包含未知/重复查询参数时返回 INPUT_INVALID。'),
    'UnprocessableEntityTaskDetail': ('422', '无效的 include_result 或 usage_type 返回 INPUT_INVALID；最终收据不支持所请求的计量单位时返回 USAGE_TYPE_UNSUPPORTED。'),
    'TooManyRequests': ('429', '队列已满（`QUEUE_FULL`）或输入处理繁忙（`IMAGE_FETCH_CAPACITY`、`DOCUMENT_PREPROCESS_CAPACITY`）时降低并发，'
                        '用原幂等键和原请求体退避重试异步提交。`STORAGE_QUOTA` 需等待存储配额释放。'),
    'BadGateway': ('502', '输出无效/超限、图片获取失败或上游异常。'),
    'ServiceUnavailable': ('503', '`SERVICE_UNAVAILABLE` 表示内部异常，`retryable=false`，不要自动重发。'
                           '鉴权或目录暂不可用（`AUTH_UNAVAILABLE`、`MODELS_UNAVAILABLE`）时可退避重试查询。'
                           '配置异常（`BINDING_INVALID`、`MODEL_CATALOG_INVALID`）请联系管理员。'
                           '暂停新任务（`MODEL_SUBMISSIONS_CLOSED`）或存储空间不足（`STORAGE_FULL`）时等待恢复。'
                           '异步提交结果不明时，已有任务 ID 就查询原任务，否则仅用原幂等键和原请求体确认是否受理。'),
    'GatewayTimeout': ('504', '入口等待上游超时，可能返回非 JSON 响应；不可自动重放。'),
}

RESPONSES = {}
for resp_name, (code, desc) in ERROR_RESPONSES.items():
    resp = json_response(desc, ref('ApiError'), {'X-Request-ID': href('XRequestId')})
    if code in ('413', '504'):
        resp['content']['text/html'] = {'schema': {'type': 'string'}, 'example': '<html>Gateway error</html>'}
    RESPONSES[resp_name] = resp

RESPONSE_CODE_MAP = {
    '400': 'BadRequest',
    '401': 'Unauthorized',
    '403': 'Forbidden',
    '404': 'NotFound',
    '408': 'RequestTimeout',
    '409': 'ConflictIdempotency',
    '410': 'Gone',
    '413': 'PayloadTooLarge',
    '415': 'UnsupportedMediaType',
    '422': 'UnprocessableEntity',
    '429': 'TooManyRequests',
    '502': 'BadGateway',
    '503': 'ServiceUnavailable',
    '504': 'GatewayTimeout',
}

P = {}


SYNC_RETRY_GUIDE = (
    '\n\n### 生成请求的同步超时与重试\n\n'
    f'- MaaS 按模型设置调用 GPUStack 的总时限。{TEXT_MODEL} 为 60 秒，{VISION_NAMES} 为 300 秒。'
    '流式首段正文和后续正文停顿各限 30 秒（9B）或 120 秒（Qwen4），心跳与空事件不重置计时，持续输出也不延长总时限。客户端总超时应另留上传、等待准入和网络传输时间。长请求可减少输入或调低输出上限。\n'
    '- 超时时可读取 `timeout_phase` 判断阶段。连接失败且明确未派发时返回 HTTP 503 `UPSTREAM_CONNECT_FAILED`。'
    '超时且无法确认推理结果时，非流式或开流前返回 HTTP 503 `UNKNOWN_BACKEND_ACTIVITY`。'
    '开流后 HTTP 状态仍为 200，连接可写时发送错误事件。Chat 读取 `error.code`，Responses 读取 `type=error` 事件的 `code`，错误码相同。\n'
    '- 同步请求没有幂等去重。OpenAI Python SDK 默认可能对连接错误、408、409、429 和 5xx 自动重试两次。'
    '建议设置 `max_retries=0`，由业务端决定是否重试。重复提交可能重复执行并产生多笔用量。\n'
    '- 先检查 HTTP 状态码和 `Content-Type`。MaaS 的 HTTP 错误以 JSON 返回时，`error` 对象包含 `code`、`message`、`retryable` 和 `request_id`。'
    '入口可能返回 HTML 或空响应，`X-Request-ID` 也可能缺失。开流后请按 HTTP 200 下的 SSE 事件判断结果。\n'
    '- 仅当 `retryable=true` 且命中以下未派发错误时，建议自动重试。'
    '429 限于 `SYNC_CAPACITY`、`SYNC_CONTROLLER_CAPACITY`，503 限于 `AUTH_UNAVAILABLE`、`CAPACITY_UNAVAILABLE`、`UPSTREAM_CONNECT_FAILED`。'
    '在业务总时限内最多重试 3 次，例如依次等待 1、2、4 秒并加入随机抖动。若收到 `Retry-After`，至少等待指定时间。服务不保证返回该头。\n'
    '- 推理上游明确拒绝时，`UPSTREAM_REJECTED` 可保留 400、401、403、404、413、415、422。'
    '上游推理返回 429 或 5xx 时，MaaS 通常返回 503 `UNKNOWN_BACKEND_ACTIVITY`。\n'
    '- 其他错误、请求发出后超时、断流或结果不明时禁止自动重发。保留请求 ID、模型和时间，'
    '若发送了 `X-Request-ID`，可用该值查询 `GET /maas/v1/usage-requests/{request_id}`。'
    '也可通过 `GET /maas/v1/usages` 核对同步收据。未查到收据也无法证明请求未执行。'
)

# HTTP status, component suffix, customer guidance, examples (code, summary, message).
SYNC_ERRORS = {
    '400': ('BadRequest', '上游拒绝请求，检查模型输入与参数组合。入口也会拒绝带查询参数的请求。', [
        ('UPSTREAM_REJECTED', '上游拒绝请求', 'Inference rejected by upstream'),
    ]),
    '401': ('Unauthorized', '检查 Bearer 凭据是否缺失或未登记。', [
        ('UNAUTHENTICATED', '需要有效的推理凭据', 'Supply a registered inference key'),
    ]),
    '403': ('Forbidden', '检查凭据和模型访问权限。`AUTH_REVOKED` 表示凭据绑定已撤销。', [
        ('AUTH_DENIED', '鉴权被拒绝', 'Credential or model access denied'),
        ('MODEL_FORBIDDEN', '模型未授权', 'Model not allowed for this credential'),
    ]),
    '404': ('NotFound', '模型未登记。核对 `GET /maas/v1/models` 返回的模型 ID。', [
        ('MODEL_NOT_FOUND', '模型未登记', 'Model capability not registered'),
    ]),
    '408': ('RequestTimeout', '入口读取请求超时。检查上传连接，可能没有响应体。', []),
    '409': ('ModelRevisionChanged', '`MODEL_REVISION_CHANGED` 表示模型配置在参数校验后、派发前发生变化。'
            '请重新确认模型配置，禁止自动重发。', [
        ('MODEL_REVISION_CHANGED', '模型配置已变化', 'Registered model configuration changed'),
    ]),
    '413': ('PayloadTooLarge', f'缩小请求体（默认 20 MiB）。{VISION_NAMES} 图片解码后合计最多 10 MiB，每张宽 × 高最多 {VISION_CHAT_MAX_PIXELS:,} 像素。', [
        ('REQUEST_SIZE', 'JSON 请求体超限', 'JSON request exceeds configured limit'),
        ('INPUT_SIZE', '图片解码后总大小超限', 'Image exceeds decoded byte limit'),
        ('IMAGE_PIXELS', 'Qwen4 单张图片像素超限', f'Image exceeds {VISION_CHAT_MAX_PIXELS:,} pixels'),
    ]),
    '415': ('UnsupportedMediaType', f'`IMAGE_FORMAT` 表示图片未通过 MaaS 校验。{VISION_NAMES} 请使用静态 JPEG 或 PNG，'
            '确保 data URL 声明与图片内容一致。`UPSTREAM_REJECTED` 表示推理上游返回了 415，'
            'MaaS 保留该状态码并返回统一错误体。', [
        ('IMAGE_FORMAT', '图片媒体类型不支持', 'Unsupported data URL media type'),
        ('UPSTREAM_REJECTED', '推理上游返回 415', 'Inference rejected by upstream'),
    ]),
    '422': ('UnprocessableEntity', '`SYNC_INPUT` 表示 JSON、消息或生成参数无效，`SYNC_UNSUPPORTED` 表示模型不支持此接口。'
            f'{TEXT_MODEL} 仅接受文本。{VISION_NAMES} 遇到 `IMAGE_BASE64` 或 `IMAGE_INVALID` 时检查编码和图片内容。', [
        ('SYNC_INPUT', f'{VISION_NAMES} 请求开启思考', 'Qwen4 only supports thinking disabled'),
        ('IMAGE_BASE64', '图片编码无效', 'Invalid base64 image'),
        ('IMAGE_INVALID', '图片数据无效', 'Input must be a valid PNG or JPEG'),
    ]),
    '429': ('TooManyRequests', '`SYNC_CAPACITY` 表示同步请求的并发名额已满，`SYNC_CONTROLLER_CAPACITY` 表示 MaaS 同步入口已满。'
            '两者均未派发推理。降低并发，仅在 `error.retryable=true` 时有限退避重试。', [
        ('SYNC_CAPACITY', '模型并发已满', 'Synchronous admission capacity reached'),
        ('SYNC_CONTROLLER_CAPACITY', '控制器并发已满', 'Synchronous controller capacity is full (available_memory)'),
    ]),
    '502': ('BadGateway', '上游输出格式无效（`OUTPUT_INVALID`）、超限（`OUTPUT_SIZE`）、编码不支持（`OUTPUT_ENCODING`），'
            '或入口与服务通信失败。推理可能已执行，禁止自动重发。', [
        ('OUTPUT_INVALID', '上游 JSON 无效', 'Upstream returned invalid JSON'),
        ('OUTPUT_SIZE', '输出超限', 'Inference output exceeds limit'),
        ('OUTPUT_ENCODING', '上游使用压缩编码', 'Compressed responses are unsupported'),
    ]),
    '503': ('ServiceUnavailable', '仅当 `error.retryable=true` 且错误码为 `AUTH_UNAVAILABLE`、`CAPACITY_UNAVAILABLE` 或 `UPSTREAM_CONNECT_FAILED` 之一时，才可退避重试。'
            '分别表示鉴权暂不可用、没有有效执行额度或连接未建立，均未发送推理请求。模型刚启动时，详情可能已可查，执行额度仍在更新。\n\n'
            '维护暂停（`MAINTENANCE_PAUSED`）或后端隔离（`BACKEND_QUARANTINED`）时等待恢复。'
            '配置异常（`BINDING_INVALID`、`MODEL_CATALOG_INVALID`）或请求在执行前关闭（`EXECUTION_NOT_STARTED`）时请联系管理员。\n\n'
            '`UNKNOWN_BACKEND_ACTIVITY` 表示推理结果未知。`SERVICE_UNAVAILABLE` 表示内部异常，推理可能已经执行。'
            '两者均返回 `retryable=false`。请保留请求 ID、模型和时间，先核对收据。即使旧版服务提示可重试，也不要自动重发。', [
        ('AUTH_UNAVAILABLE', '鉴权服务暂不可用', 'Upstream authentication unavailable'),
        ('UPSTREAM_CONNECT_FAILED', '连接未建立，未发送推理请求', 'Could not connect to GPUStack'),
        ('CAPACITY_UNAVAILABLE', '执行容量暂不可用', 'Model execution capacity is unavailable'),
        ('UNKNOWN_BACKEND_ACTIVITY', '推理结果未知，禁止自动重发', 'Upstream completion is unconfirmed'),
        ('SERVICE_UNAVAILABLE', '应用内部异常，禁止自动重发', 'Service temporarily unavailable'),
    ]),
    '504': ('GatewayTimeout', '入口等待上游超时。推理结果未知，禁止自动重发。', []),
    'default': ('UnexpectedError', '其他 HTTP 错误（如 500）。响应格式不确定，保留排查信息，禁止自动重发。', []),
}


def sync_errors(*, responses):
    """Keep the two HTTP envelopes separate from task errors and in-stream events."""
    overrides = {}
    for status, (suffix, description, examples) in SYNC_ERRORS.items():
        name = ('Responses' if responses and examples else 'Sync') + suffix
        overrides[status] = name
        content = {}
        if examples:
            media = content['application/json'] = {'schema': ref('ApiError'), 'examples': {}}
            for code, summary, message in examples:
                retryable = code in ('SYNC_CAPACITY', 'SYNC_CONTROLLER_CAPACITY', 'AUTH_UNAVAILABLE', 'CAPACITY_UNAVAILABLE', 'UPSTREAM_CONNECT_FAILED')
                error = {'code': code, 'message': message, 'retryable': retryable, 'request_id': 'req_example'}
                if responses and code not in ('REQUEST_SIZE', 'SERVICE_UNAVAILABLE'):
                    kind = {'401': 'authentication_error', '403': 'permission_error', '429': 'rate_limit_error'}
                    error['type'] = kind.get(status, 'server_error' if status.startswith('5') else 'invalid_request_error')
                    error['param'] = None
                    if code == 'SYNC_INPUT':
                        error.update(message='Only enable_thinking=false is supported', param='chat_template_kwargs')
                media['examples'][code] = {'summary': summary, 'value': {'error': error}}
        if status in ('400', '408', '413', '502', '504'):
            content['text/html'] = {'schema': {'type': 'string'}, 'example': f'<html>Gateway error {status}</html>'}
        if status == 'default':
            content['*/*'] = {'schema': {}}
        RESPONSES[name] = {'description': description, 'headers': {'X-Request-ID': href('XRequestId')}, 'content': content}
    return overrides


def add(path, method, operation, summary, description, tag, success, body=None, params=(), codes=(), overrides=None):
    op = {
        'operationId': operation,
        'summary': summary,
        'description': description,
        'tags': [tag],
        'parameters': list(params),
        'responses': {},
    }
    for status, resp in success.items():
        op['responses'][str(status)] = resp
    base_codes = ['401', '403', '422', '503', '504']
    if method == 'post' and body is not None:
        base_codes.append('413')
    for code in sorted(set(base_codes) | set(codes)):
        comp_name = (overrides or {}).get(code) or RESPONSE_CODE_MAP[code]
        op['responses'][code] = rref(comp_name)
    if body is not None:
        op['requestBody'] = body
    P.setdefault(path, {})[method] = op


jsonbody = lambda name: {'required': True, 'content': {'application/json': {'schema': ref(name)}}}

std_headers = {'X-Request-ID': href('XRequestId')}
task_created_headers = {'X-Request-ID': href('XRequestId'), 'Location': href('Location')}
sync_headers = {
    'X-Request-ID': href('XRequestId'),
    'X-Usage-ID': href('XUsageId'),
    'Cache-Control': href('CacheControlNoStore'),
}
usage_headers = {
    'X-Request-ID': href('XRequestId'),
    'Cache-Control': href('CacheControlNoStore'),
}

inline_example = {
    'model': 'PP-OCRv4',
    'input': {
        'image': {
            'image_base64': 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAQAAAADCAIAAAA7ljmRAAAAE0lEQVR4nGP8//8/AwwwwVnoHABvLQMDNeDq7AAAAABJRU5ErkJggg=='
        }
    },
    'parameters': {},
    'timeout_seconds': 120,
    'max_attempts': 1,
}
url_example = {
    'model': 'PP-OCRv4',
    'input': {'image': {'image_url': 'https://example.org/replace-with-public-image.png'}},
    'parameters': {},
    'timeout_seconds': 120,
    'max_attempts': 1,
}
ref_example = {
    'model': 'PP-OCRv4',
    'input': {'image': {'artifact_id': 'art_REPLACE_WITH_UPLOADED_ID'}},
    'parameters': {},
    'timeout_seconds': 120,
    'max_attempts': 1,
}

# 1. /maas/v1/ocr
add(
    '/maas/v1/ocr',
    'post',
    'submitOcrTask',
    '提交异步 OCR 任务（快捷入口）',
    '仅受理标准 OCR 模型（`PP-OCRv4` / 兼容名 `ocr.default`）。提交其他模型返回 `422/INPUT_INVALID`。\n\n'
    '- 将顶层图片字段转换为任务 `input.image`，任务总期限固定为 120 秒。\n'
    '- 新任务返回 `202`，幂等复用返回 `200`，并通过 `Location` 返回任务查询路径。\n'
    '- 幂等键按优先级依次取 `Idempotency-Key`、去首尾空白后非空的 `X-Request-ID`、请求体 `request_id`，均缺失时自动生成（超过 128 字符的备用 ID 按 SHA-256 映射）。如需安全重试，请显式传入稳定键；与 `/maas/v1/tasks` 共享项目内幂等空间。',
    '异步任务',
    {
        202: json_response('新任务已受理。', ref('TaskView'), copy.deepcopy(task_created_headers)),
        200: json_response('幂等复用，返回原任务当前状态。', ref('TaskView'), copy.deepcopy(task_created_headers)),
    },
    jsonbody('AsyncOCRRequest'),
    params=[pref('IdempotencyKeyOptional'), pref('XRequestIdHeader')],
    codes=['400', '404', '408', '409', '415', '429'],
    overrides={'400': 'BadRequestIdempotency'},
)
P['/maas/v1/ocr']['post']['requestBody']['content']['application/json']['examples'] = {
    'base64': {'summary': '通用文字识别 · 内嵌图片',
               'value': {'model': 'PP-OCRv4', 'image_base64': inline_example['input']['image']['image_base64']}},
    'withoutBoxes': {
        'summary': '通用文字识别 · 省略行坐标',
        'value': {
            'model': 'PP-OCRv4',
            'image_base64': inline_example['input']['image']['image_base64'],
            'return_boxes': False,
            'max_attempts': 1,
        }
    },
    'url': {'summary': '通用文字识别 · 公网图片 URL',
            'value': {'model': 'PP-OCRv4', 'image_url': url_example['input']['image']['image_url']}},
}

# 2. /maas/v1/chat/completions
sum_prompt = '17 + 25 等于多少？只回答数字。'
add(
    '/maas/v1/chat/completions',
    'post',
    'createChatCompletion',
    'Chat Completions 文本生成、多图理解与单图 OCR',
    '单图 OCR 使用 `PP-OCRv4`，仅支持非流式（`stream=false`）。先确认 `choices[0].message.content` 存在且为字符串，再解析其中的 OCR JSON。\n\n'
    f'### `{TEXT_MODEL}` · 纯文本\n\n'
    '- 不接受 `response_format`，普通文本也请省略此参数。传入 `seed` 会返回 `422 SYNC_INPUT`。\n'
    f'{TEXT_LIMITS}'
    '- 可选 `min_tokens`（整数 0–2048）。省略或 0 允许自然结束。超过请求上限返回 `422 SYNC_INPUT`。'
    '若只超过调整后的有效上限，则返回 `400 UPSTREAM_REJECTED`。例如输入 2047 token、请求上限 512 时，'
    '`min_tokens=1` 可生成 1 个 token，`min_tokens=2` 会被拒绝。Chat 不回显有效上限。'
    'OpenAI Python SDK 通过 `extra_body` 传递 `min_tokens`。\n\n'
    f'### {VISION_NAMES} · 文本与多图\n\n'
    '- 为兼容 OpenAI Chat Completions 的消息格式，只允许在 `user` 消息中放图片。'
    '如果 `assistant` 历史消息需要带图，请改用 `POST /maas/v1/responses`，将图片作为 `input_image` 传入。\n'
    '- 在 `messages[].content` 中按顺序放 `text` 和 `image_url`，图片使用 `image_url.url` 内嵌 JPEG/PNG。每次最多 60 张，解码后合计 10 MiB，请求体默认 20 MiB。\n'
    '- `response_format.type` 可选 `text`、`json_object` 或 `json_schema`。结构定义放在 `response_format.json_schema.schema`。流式需拼接正文，在 `finish_reason=stop` 且收到 `[DONE]` 后再解析 JSON。\n'
    f'- 可选参数 `seed`（例如 `"seed": 42`）。{SEED_DESCRIPTION}\n'
    f'{VISION_LIMITS}\n'
    f'### 共同规则（{GENERATION_MODELS}）\n\n'
    '- `messages` 必须包含 `user` 消息。只支持 `system`、`user`、`assistant` 角色。\n'
    '- 通过 `max_completion_tokens` 指定输出上限，仍兼容 `max_tokens`。最多指定一个非空整数，默认 512。\n'
    '- 仅支持关闭思考，开启时返回 422。可省略 `chat_template_kwargs` 或指定 `chat_template_kwargs.enable_thinking=false`。'
    'OpenAI Python SDK 通过 `extra_body` 传递扩展参数 `chat_template_kwargs`。'
    '不支持 `reasoning_effort`、`reasoning`、`store`、`tools`、`stop` 和 `n`。'
    '请只传列出的参数，整数使用 JSON 整数（如 `1`），传 `1.0` 会返回 422。\n'
    '- 非流式响应从 `choices[0].message.content` 读取正文。`usage` 可省略、为 null 或只含部分计数。用响应头 `X-Usage-ID` 查询最终收据。\n'
    '- 设置 `stream=true` 时响应为 `text/event-stream`。\n'
    '- 流式按空行分隔 SSE 事件。对 `choices` 非空的分片，先拼接 `choices[0].delta.content`，再看 `finish_reason`。生成结束后继续读取，直到收到 `data: [DONE]`。\n'
    '- `stream_options.include_usage=true` 且上游提供用量时，`[DONE]` 前会收到 `choices=[]` 的用量分片。不要对空数组取第一项。'
    '省略或设为 false 只影响该分片的返回，MaaS 仍在发送 `[DONE]` 前写入成功收据。流式响应不带 `X-Usage-ID`，'
    '可按调用方请求号核查，或通过 `GET /maas/v1/usages` 按 `model`、时间范围和 `source_type=sync` 核对。\n'
    '- 透传保留最后一个独立用量分片。上游 `choices=[]` 且含 `usage` 键（含 null）才算独立报告。'
    '若在生成结束前报告、重复报告或流内非空字符串 ID 冲突，收据标记 `tokens.status=unavailable` 和 `UPSTREAM_USAGE_INVALID`。'
    '即使收到统计值，对账仍以收据为准。\n'
    '- 开流前的错误使用 HTTP 错误状态码。开流后若收到 `error` 或连接关闭前未收到 `[DONE]`，无法确认完整结束，请先核对收据。\n'
    '- Chat 的 HTTP 错误直接读取 `error.code`，不依赖 `type` 和 `param`。' + SYNC_RETRY_GUIDE,
    'Chat Completions',
    {200: json_response('非流式 Chat JSON 或流式 SSE。', {'oneOf': [ref('ChatResponse'), ref('OCRChatResponse')]},
                        copy.deepcopy(sync_headers))},
    {'required': True, 'content': {'application/json': {
        'schema': {'oneOf': [ref('ChatRequest'), ref('TextChatRequest'), ref('VisionChatRequest')]},
        'examples': {
            'textChat': {
                'summary': f'{TEXT_MODEL} 非流式文本',
                'value': {'model': TEXT_MODEL, 'messages': [{'role': 'user', 'content': sum_prompt}],
                          'max_tokens': 64, 'stream': False},
            },
            'textChatStream': {
                'summary': f'{TEXT_MODEL} 流式文本',
                'value': {'model': TEXT_MODEL, 'messages': [{'role': 'user', 'content': sum_prompt}],
                          'max_tokens': 64, 'stream': True, 'stream_options': {'include_usage': True}},
            },
            'textSampling': {'summary': f'{TEXT_MODEL} 设置输出上限和采样参数', 'value': {
                'model': TEXT_MODEL, 'messages': [{'role': 'user', 'content': '用两句话介绍杭州。'}],
                'min_tokens': 8, 'max_completion_tokens': 128, 'temperature': 0.4, 'top_p': 0.9}},
            'textThinkingOff': {'summary': f'{TEXT_MODEL} 显式关闭思考（默认已关闭）', 'value': {
                'model': TEXT_MODEL, 'messages': [{'role': 'user', 'content': '17 + 25 等于多少？只回答数字。'}],
                'chat_template_kwargs': {'enable_thinking': False}}},
            'visionText': {'summary': f'{VISION_CHAT_MODEL} 纯文本对话', 'value': {
                'model': VISION_CHAT_MODEL, 'messages': [{'role': 'system', 'content': '回答要简短。'},
                                                        {'role': 'user', 'content': '什么是显存？'}],
                'max_completion_tokens': 128}},
            'visionSeed': {'summary': f'{VISION_CHAT_MODEL} 纯文本请求并指定随机种子', 'value': {
                'model': VISION_CHAT_MODEL, 'messages': [{'role': 'user', 'content': '为春天写一句短诗。'}],
                'seed': 42}},
            'visionJsonObject': {'summary': f'{VISION_CHAT_MODEL} 生成 JSON 对象', 'value': {
                'model': VISION_CHAT_MODEL, 'messages': [{'role': 'user', 'content': '只输出 JSON 对象，字段 a 的值为 42。'}],
                'response_format': {'type': 'json_object'}, 'max_completion_tokens': 64}},
            'chatOCR': {
                'summary': '通用文字识别 · PP-OCRv4 单图',
                'value': {'model': 'PP-OCRv4', 'stream': False, 'messages': [{
                    'role': 'user', 'content': [{
                        'type': 'image_url', 'image_url': {'url': inline_example['input']['image']['image_base64']},
                    }],
                }]},
            },
        },
    }}},
    params=[pref('SyncRequestId')], codes=SYNC_ERRORS, overrides=sync_errors(responses=False),
)
chat_media = P['/maas/v1/chat/completions']['post']['responses']['200']['content']
text_chat_usage = {
    'prompt_tokens': 27, 'completion_tokens': 3, 'total_tokens': 30,
    'completion_tokens_details': {'reasoning_tokens': 0},
}
chat_media['application/json']['examples'] = {
    'textChat': {
        'summary': f'{TEXT_MODEL} 纯文本回复',
        'description': '以 17 + 25 为例。标识、时间和用量为示意值，省略部分上游扩展字段。',
        'value': {
            'id': 'chatcmpl-example-001', 'object': 'chat.completion', 'created': 1797414728, 'model': TEXT_MODEL,
            'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': '42', 'refusal': None,
                                                'audio': None, 'function_call': None, 'reasoning': None},
                         'logprobs': None, 'finish_reason': 'stop'}],
            'usage': text_chat_usage,
        },
    },
    'visionChat': {
        'summary': f'{VISION_CHAT_MODEL} 双图颜色识别，按指定格式生成 JSON',
        'description': '对应 visionChat 请求。解析 message.content 后，first 和 second 分别是第一张和第二张图片的颜色。',
        'value': {
            'id': 'chatcmpl-colors', 'object': 'chat.completion', 'created': 1797414728, 'model': VISION_CHAT_MODEL,
            'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': '{"first":"blue","second":"red"}'},
                         'finish_reason': 'stop'}],
            'usage': {'prompt_tokens': 171, 'completion_tokens': 20, 'total_tokens': 191},
        },
    },
    'visionReport': {
        'summary': f'{VISION_CHAT_MODEL} 单图报表提取，按指定格式生成 JSON',
        'description': '对应 visionReport 请求，使用季度服务报告样本。解析 message.content 后可读取四个报表字段。',
        'value': {
            'id': 'chatcmpl-example-002', 'object': 'chat.completion', 'created': 1797414728, 'model': VISION_CHAT_MODEL,
            'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': json.dumps({
                'report_id': 'QSR-2026-0410', 'ticket_count': 128, 'average_minutes': 12, 'status': 'Complete',
            })}, 'finish_reason': 'stop'}],
            'usage': {'prompt_tokens': 1185, 'completion_tokens': 42, 'total_tokens': 1227,
                      'prompt_tokens_details': {'cached_tokens': 0}, 'completion_tokens_details': {'reasoning_tokens': 0}},
            'timings': {'cache_n': 0, 'prompt_n': 1185, 'prompt_ms': 454.9, 'prompt_per_token_ms': 0.384,
                        'prompt_per_second': 2605.0, 'predicted_n': 42, 'predicted_ms': 155.6,
                        'predicted_per_token_ms': 3.705, 'predicted_per_second': 269.9, 'decode_windows': 7,
                        'decode_window_tokens': 42, 'draft_n': 37, 'draft_n_accepted': 35},
        },
    },
}


def chat_chunk(model, ident, delta=None, finish=None, **extra):
    """Use the same envelope for every event of a completion, including its usage."""
    choices = [] if delta is None else [{'index': 0, 'delta': delta, 'finish_reason': finish}]
    if choices and model == TEXT_MODEL:
        choices[0]['logprobs'] = None
    return {'id': ident, 'object': 'chat.completion.chunk', 'created': 1797414728,
            'model': model, 'choices': choices, **extra}


def chat_stream_example(summary, frames, description):
    data = ''.join('data: ' + json.dumps(frame, ensure_ascii=False, separators=(',', ':')) + '\n\n'
                   for frame in frames)
    if 'error' not in frames[-1]:
        data += 'data: [DONE]\n\n'
    return {'summary': summary, 'description': description, 'value': data}


start_delta = {'role': 'assistant', 'content': ''}
chat_media['text/event-stream'] = {
    'schema': {'type': 'string', 'description': (
        '每个 SSE 事件以 data: 开头，以空行分隔。x-sse-data-schema 描述两种 JSON 事件，分别见 ChatCompletionChunk 和 ChatStreamError。'
        '先检查 error，再按 choices 是否为空区分用量分片与生成分片。不要依赖 id、created 或 index。末尾的 [DONE] 是纯文本标记，不能作为 JSON 解析。'
        '仅收到 stop 和 [DONE] 时才将拼接的结构化正文作为完整 JSON 解析。length 后也可收到 [DONE]。'
        '若上游未报告用量，生成结束后会直接发送 [DONE]，收据的 tokens.status 为 unavailable。')},
    'x-sse-data-schema': {'oneOf': [ref('ChatCompletionChunk'), ref('ChatStreamError')]},
    'examples': {
        'textChatStream': chat_stream_example(f'{TEXT_MODEL} 文本生成与用量', [
            chat_chunk(TEXT_MODEL, 'chatcmpl-text', start_delta),
            chat_chunk(TEXT_MODEL, 'chatcmpl-text', {'content': '4'}),
            chat_chunk(TEXT_MODEL, 'chatcmpl-text', {'content': '2'}),
            chat_chunk(TEXT_MODEL, 'chatcmpl-text', {'content': ''}, 'stop'),
            chat_chunk(TEXT_MODEL, 'chatcmpl-text', usage={
                **text_chat_usage,
                'time_to_first_token_ms': 61, 'time_per_output_token_ms': 13, 'tokens_per_second': 76.92,
            }),
        ], '开启 include_usage。拼接两段正文得到 42，读取用量后等待 [DONE]。'),
        'visionChatStream': chat_stream_example(f'{VISION_CHAT_MODEL} 双图 JSON 输出、引擎耗时与用量', [
            chat_chunk(VISION_CHAT_MODEL, 'chatcmpl-vision', start_delta),
            chat_chunk(VISION_CHAT_MODEL, 'chatcmpl-vision', {'content': '{"first":"blue",'}),
            chat_chunk(VISION_CHAT_MODEL, 'chatcmpl-vision', {'content': '"second":"red"}'}),
            chat_chunk(VISION_CHAT_MODEL, 'chatcmpl-vision', {}, 'stop', usage=None, timings={
                'cache_n': 0, 'prompt_n': 171, 'prompt_ms': 197.7, 'prompt_per_token_ms': 1.156,
                'prompt_per_second': 864.9, 'predicted_n': 20, 'predicted_ms': 70.4,
                'predicted_per_token_ms': 3.52, 'predicted_per_second': 284.1,
                'decode_windows': 4, 'decode_window_tokens': 20, 'draft_n': 17, 'draft_n_accepted': 17,
            }),
            chat_chunk(VISION_CHAT_MODEL, 'chatcmpl-vision', usage={
                'prompt_tokens': 171, 'completion_tokens': 20, 'total_tokens': 191,
                'prompt_tokens_details': {'cached_tokens': 0}, 'completion_tokens_details': {'reasoning_tokens': 0},
                'time_to_first_token_ms': 108, 'time_per_output_token_ms': 14.26, 'tokens_per_second': 70.11,
            }),
        ], '开启 include_usage。为便于阅读，合并了正文分片。timings 在 stop 分片中，累计用量在下一条分片中。'),
        'truncatedChatStream': chat_stream_example(f'{TEXT_MODEL} 达到输出上限', [
            chat_chunk(TEXT_MODEL, 'chatcmpl-short', start_delta),
            chat_chunk(TEXT_MODEL, 'chatcmpl-short', {'content': '1'}, 'length'),
        ], '未请求用量分片。最后一条生成分片仍有正文，收到 [DONE] 也不表示正文完整。'),
        'failedChatStream': chat_stream_example(f'{TEXT_MODEL} 流开始后上游未确认结束', [
            chat_chunk(TEXT_MODEL, 'chatcmpl-failed', start_delta),
            chat_chunk(TEXT_MODEL, 'chatcmpl-failed', {'content': '4'}),
            {'error': {'code': 'UNKNOWN_BACKEND_ACTIVITY', 'message': 'The completion stream ended without confirmation',
                       'retryable': False, 'request_id': 'req_example'}},
        ], 'HTTP 状态码已为 200。流内错误后没有 [DONE]，请保留 request_id 核对请求。'),
    },
}


def color_image(color):
    """Small inline samples let Swagger clients submit a complete two-image request."""
    buf = BytesIO()
    Image.new('RGB', (224, 224), color).save(buf, format='PNG')
    return {'type': 'input_image', 'image_url': 'data:image/png;base64,' + base64.b64encode(buf.getvalue()).decode()}


text_input = {'model': TEXT_MODEL, 'input': sum_prompt, 'max_output_tokens': 64, 'temperature': 0}
vision_input = {'model': LISTED_VISION_MODELS[0], 'input': sum_prompt, 'max_output_tokens': 32, 'temperature': 0}
response_examples = {
    'visionNVFP4': {'summary': f'{NVFP4_ID} 非流式文本', 'value': {**vision_input, 'model': NVFP4_ID}},
    'text': {'summary': f'{TEXT_MODEL} 非流式文本', 'value': text_input},
    'textHistory': {'summary': f'{TEXT_MODEL} 用 instructions 和消息历史继续对话', 'value': {
        'model': TEXT_MODEL, 'instructions': '只回答数字。', 'input': [
            {'role': 'user', 'content': '17 + 25 等于多少？'},
            {'role': 'assistant', 'content': '42'},
            {'role': 'user', 'content': '再加 8 等于多少？'}]}},
    'textStream': {'summary': f'{TEXT_MODEL} 流式文本', 'value': {**text_input, 'stream': True}},
    'textThinkingOff': {'summary': f'{TEXT_MODEL} 显式指定 reasoning.effort=none', 'value': {
        'model': TEXT_MODEL, 'input': '17 + 25 等于多少？只回答数字。', 'reasoning': {'effort': 'none'}}},
    'visionSeed': {'summary': f'{VISION_CHAT_MODEL} 纯文本请求并指定随机种子', 'value': {
        'model': LISTED_VISION_MODELS[0], 'input': '为春天写一句短诗。', 'seed': 42}},
    'visionImages': {'summary': f'{VISION_CHAT_MODEL} 多图输入，输出普通文本', 'value': {
        'model': LISTED_VISION_MODELS[0], 'input': [{'role': 'user', 'content': [
            {'type': 'input_text', 'text': '按顺序说出两张图片的颜色。'}, color_image('blue'), color_image('red')]}]}},
    'visionJsonObject': {'summary': f'{VISION_CHAT_MODEL} 双图输入，返回 JSON 对象', 'value': {
        'model': VISION_CHAT_MODEL, 'input': [{'role': 'user', 'content': [
            {'type': 'input_text', 'text': 'Return a JSON object with string fields first and second for these colors in order. Use lowercase English names.'},
            color_image('blue'), color_image('red')]}],
        'text': {'format': {'type': 'json_object'}}, 'max_output_tokens': 64, 'temperature': 0}},
    'visionText': {'summary': f'{VISION_CHAT_MODEL} 非流式文本', 'value': vision_input},
    'stream': {'summary': f'{VISION_CHAT_MODEL} 流式文本', 'value': {**vision_input, 'stream': True}},
    'visionSchema': {'summary': f'{VISION_CHAT_MODEL} 多图输入，按指定格式生成 JSON', 'value': {
        'model': LISTED_VISION_MODELS[0], 'max_output_tokens': 64, 'temperature': 0,
        'input': [{'role': 'user', 'content': [
            {'type': 'input_text', 'text': '按顺序填写两张图片的颜色。返回 JSON，字段为 first 和 second，使用小写英文颜色名。'},
            color_image('blue'), color_image('red')]}],
        'text': {'format': {'type': 'json_schema', 'name': 'colors', 'strict': True,
                            'schema': {'type': 'object', 'additionalProperties': False,
                                       'properties': {'first': {'type': 'string'}, 'second': {'type': 'string'}},
                                       'required': ['first', 'second']}}}}},
}
response_examples['visionSchemaStream'] = {
    'summary': f'{VISION_CHAT_MODEL} 多图输入，流式返回符合 JSON Schema 的文本',
    'value': {**response_examples['visionSchema']['value'], 'stream': True},
}
chat_examples = P['/maas/v1/chat/completions']['post']['requestBody']['content']['application/json']['examples']
# Match the offline request produced by tests/maas/qwen4_report.sh --prepare.
report_png = (ROOT / 'tests/ovisocr3/fixtures/service-report.png').read_bytes()
chat_examples['visionReport'] = {'summary': f'{VISION_CHAT_MODEL} 单图报表提取，按指定格式生成 JSON', 'value': {
    'model': VISION_CHAT_MODEL, 'temperature': 0, 'max_tokens': 256, 'stream': False,
    'messages': [{'role': 'user', 'content': [
        {'type': 'text', 'text': '读取季度服务报告表格，返回 JSON。report_id 和 status 保留原文及大小写，'
                                 'ticket_count 为工单数，average_minutes 为平均处理时长（整数分钟）。'},
        {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,' + base64.b64encode(report_png).decode()}},
    ]}],
    'response_format': {'type': 'json_schema', 'json_schema': {
        'name': 'service_report', 'strict': True,
        'schema': {'type': 'object', 'additionalProperties': False,
                   'properties': {'report_id': {'type': 'string'}, 'ticket_count': {'type': 'integer'},
                                  'average_minutes': {'type': 'integer'}, 'status': {'type': 'string'}},
                   'required': ['report_id', 'ticket_count', 'average_minutes', 'status']}}},
}}
chat_vision = {
    'model': VISION_CHAT_MODEL, 'max_tokens': 128, 'temperature': 0,
    'messages': [{'role': 'user', 'content': [
        {'type': 'text', 'text': 'Name both colors in order in JSON. Use lowercase English for first and second.'},
        *[{'type': 'image_url', 'image_url': {'url': color_image(color)['image_url']}} for color in ('blue', 'red')],
    ]}],
    'response_format': {'type': 'json_schema', 'json_schema': {
        'name': 'colors', 'strict': True,
        'schema': {'type': 'object', 'additionalProperties': False,
                   'properties': {'first': {'type': 'string'}, 'second': {'type': 'string'}},
                   'required': ['first', 'second']}}},
}
chat_examples['visionNVFP4'] = {'summary': f'{NVFP4_ID} 多图输入，按指定格式生成 JSON',
                                'value': {**chat_vision, 'model': NVFP4_ID}}
chat_examples['visionChat'] = {'summary': f'{VISION_CHAT_MODEL} Chat 多图输入，按指定格式生成 JSON', 'value': chat_vision}
chat_examples['visionChatStream'] = {
    'summary': f'{VISION_CHAT_MODEL} Chat 多图输入，流式返回 JSON 和用量',
    'value': {**copy.deepcopy(chat_vision), 'stream': True, 'stream_options': {'include_usage': True}},
}
add(
    '/maas/v1/responses', 'post', 'createResponse', '文本与多图 Responses',
    'OpenAI SDK 的 `base_url` 使用入口根地址加 `/maas/v1`。思考模式固定关闭，开启时返回 422。\n\n'
    f'### `{TEXT_MODEL}` · 纯文本\n\n'
    '- `input` 传消息数组时至少需要一条 `user` 消息。仅支持普通文本，传入 `json_object` 或 `json_schema` 会返回 `422 SYNC_INPUT`。\n'
    f'{TEXT_LIMITS}'
    '- 响应字段 `max_output_tokens` 可回显有效上限。实测输入 2047 token，默认上限缩至 1，'
    '生成 1 个 token 后返回 `incomplete`，原因为 `max_output_tokens`。实际生成量见 `usage.output_tokens`。\n\n'
    f'### {VISION_NAMES} · 文本与多图\n\n'
    '- `input` 传消息数组时可省略 `user` 消息。只有 `user` 和 `assistant` 消息可含图片，`system` 和 `developer` 仅接受文本。'
    '违反角色限制时 MaaS 在派发前返回 `422 SYNC_INPUT`，`error.param=input`。\n'
    '- 若只要求 JSON 对象，传 `"text":{"format":{"type":"json_object"}}`，在提示词中要求 JSON。'
    '此模式不接受 `schema`、`name` 或 `strict`。需要约束字段时使用 `text.format.type=json_schema`，结构定义放在 `text.format.schema`。\n'
    f'- OpenAI Python SDK 通过 `extra_body` 传递可选参数 `seed`。{SEED_DESCRIPTION}\n'
    f'{VISION_LIMITS}\n'
    f'### 共同规则（{GENERATION_MODELS}）\n\n'
    '- `input` 可传非空字符串或消息数组。通过 `max_output_tokens` 指定输出上限。普通文本可省略 `text`。\n'
    '- 所有支持的输入均可流式或非流式返回。只支持无状态创建，不支持存储、按 ID 续聊、工具或后台执行。\n'
    '- 多轮对话请提取上一轮的回复正文，用非空字符串或 `input_text` 内容项构造 `assistant` 历史消息，见 `textHistory` 示例。'
    '将上一轮的 `response.output` 原样追加到 `input`，或直接传入 `output_text` 内容项，都会返回 `422 SYNC_INPUT`。\n'
    '- 默认关闭思考。显式配置时只传 `reasoning.effort=none` 或 `chat_template_kwargs.enable_thinking=false` 中的一种。'
    'OpenAI Python SDK 通过 `extra_body` 传递扩展参数 `chat_template_kwargs`。\n'
    '- 只接受列出的字段。不要传 `messages`、`response_format`、`stream_options`、`max_tokens`、`max_completion_tokens`、'
    '`min_tokens`、`reasoning_effort`、`tools`、`previous_response_id` 或 `background`。整数传 `1` 等 JSON 整数，传 `1.0` 会返回 422。\n'
    '- 非流式收到 HTTP 200 后先检查 `status`。当状态为 `completed` 时，遍历 `output` 中的 `message`，'
    '按顺序拼接 `content` 中各 `output_text` 项的 `text`。收到结构化输出时，先拼接，再解析 JSON。\n'
    '- `incomplete` 时检查 `incomplete_details.reason`，正文可能被截断，不要当作完整 JSON 解析。`failed` 时检查 `error`。\n'
    '- 流式以空行分隔 SSE 事件。中间事件可能缺少索引或正文。仅追加 `response.output_text.delta` 中的字符串 `delta`。'
    '即使收到 `response.output_text.done` 仍可能截断。收到 `response.completed` 后从 `response.output` 读取完整正文，再解析 JSON。\n'
    '- 流式从 `response.completed` 或 `response.incomplete` 的 `response.usage` 读取累计用量。'
    '`response.failed` 表示生成失败。收到 `error` 或未收到终态就断流时，请保留请求 ID 并先核对收据。无需等待 `[DONE]`。\n'
    '- `completed` 和 `incomplete` 且 `incomplete_details.reason=max_output_tokens` 的请求均按上游实际输入、输出用量'
    '写入一笔同步收据。达到上限时仍保留 `incomplete` 状态。其他未完成原因、原因缺失或 `failed` 均不生成成功收据。\n'
    '- 非流式生成收据时返回 `X-Usage-ID`。流式在发送对应终态事件前入账，不返回此响应头，'
    '可按调用方请求号核查，或通过 `GET /maas/v1/usages` 按 `source_type=sync`、模型与入账时间查询。\n'
    '- HTTP 服务错误通常带 `error.type` 和 `error.param`（可为 null）。请求体超限、框架校验或内部异常时可能省略这两个字段。'
    + SYNC_RETRY_GUIDE,
    'Responses',
    {200: json_response('非流式 Response 对象或流式 SSE。', ref('ModelResponse'), copy.deepcopy(sync_headers))},
    {'required': True, 'content': {'application/json': {
        'schema': ref('ResponsesRequest'), 'examples': response_examples}}},
    params=[pref('SyncRequestId')], codes=SYNC_ERRORS, overrides=sync_errors(responses=True),
)


def response_example(ident, request_key, text, input_tokens, output_tokens, *, incomplete=False):
    """Echo the paired example's parameters, overriding only the truncation scenario."""
    request = response_examples[request_key]['value']
    model = request['model']
    limit = 1 if incomplete else request['max_output_tokens']
    is_text_model = model == TEXT_MODEL
    status = 'incomplete' if incomplete else 'completed'
    message = {
        'id': 'msg_' + ident, 'type': 'message', 'role': 'assistant', 'status': status,
        'content': [{'type': 'output_text', 'text': text, 'annotations': [],
                     'logprobs': None if is_text_model else []}],
    }
    usage = {
        'input_tokens': input_tokens, 'input_tokens_details': {'cached_tokens': 0},
        'output_tokens': output_tokens, 'output_tokens_details': {'reasoning_tokens': 0},
        'total_tokens': input_tokens + output_tokens,
    }
    result = {
        'id': 'resp_' + ident, 'object': 'response', 'created_at': 1797414728, 'model': model, 'status': status,
        'incomplete_details': {'reason': 'max_output_tokens'} if incomplete else None,
        'output': [message], 'usage': usage, 'background': False, 'instructions': None, 'max_output_tokens': limit,
        'parallel_tool_calls': True, 'previous_response_id': None, 'temperature': float(request['temperature']), 'tools': [],
        'top_logprobs': None, 'truncation': 'disabled', 'user': None,
    }
    if is_text_model:
        message['phase'] = None
        usage['input_tokens_details'].update(cache_write_tokens=0, input_tokens_per_turn=[], cached_tokens_per_turn=[])
        usage['output_tokens_details'].update(tool_output_tokens=0, output_tokens_per_turn=[], tool_output_tokens_per_turn=[])
        result.update(
            metadata=None, tool_choice='none', top_p=1.0, max_tool_calls=None, prompt=None,
            prompt_cache_options=None, prompt_cache_key=None, prompt_cache_retention=None,
            reasoning={'context': None, 'effort': 'none', 'generate_summary': None, 'mode': None, 'summary': None},
            safety_identifier=None, service_tier='auto', text=None, presence_penalty=0.0, frequency_penalty=0.0,
            kv_transfer_params=None, ec_transfer_params=None, input_messages=None, output_messages=None,
        )
    else:
        result.update(error=None, metadata={}, tool_choice='auto', top_p=None, store=False,
                      reasoning={'effort': None, 'summary': None}, text=request.get('text', {'format': {'type': 'text'}}))
        if not incomplete:
            result['completed_at'] = result['created_at']
    return result


response_media = P['/maas/v1/responses']['post']['responses']['200']['content']
response_media['application/json']['examples'] = {
    'textCompleted': {
        'summary': f'{TEXT_MODEL} 文本生成完成',
        'description': f'对应 text 请求。{TEXT_MODEL} 可省略 error，返回额外的缓存与分轮用量字段。空数组表示上游没有列出分轮数据。',
        'value': response_example('text', 'text', '42', 24, 3),
    },
    'visionCompleted': {
        'summary': f'{VISION_CHAT_MODEL} 文本生成完成',
        'description': '对应 visionText 请求。',
        'value': response_example('vision', 'visionText', '42', 35, 3),
    },
    'visionJsonObjectCompleted': {
        'summary': f'{VISION_CHAT_MODEL} 双图输入，生成 JSON 对象',
        'description': '对应 visionJsonObject 请求。拼接 output_text 后解析对象，字段由提示词指定，调用方需检查字段内容。',
        'value': response_example('object', 'visionJsonObject', '{"first":"blue","second":"red"}', 176, 10),
    },
    'visionJsonSchemaCompleted': {
        'summary': f'{VISION_CHAT_MODEL} 双图输入，按 JSON Schema 输出两种颜色',
        'description': '对应 visionSchema 请求。text.format 回显格式配置。拼接 output_text 的 text 后解析 JSON。',
        'value': response_example('colors', 'visionSchema', '{"first": "blue", "second": "red"}', 169, 13),
    },
    'incomplete': {
        'summary': f'{VISION_CHAT_MODEL} 双图结构化输出达到上限',
        'description': '将 visionSchema 的 max_output_tokens 改为 1。达到上限后，按实际用量生成一笔收据并返回 X-Usage-ID。正文只有 JSON 开头，不能解析。',
        'value': response_example('short', 'visionSchema', '{"', 169, 1, incomplete=True),
    },
    'failed': {
        'summary': f'{TEXT_MODEL} 推理失败，HTTP 200 且无成功收据',
        'description': '按 MaaS 的错误处理逻辑构造。客户端检查 error，不应自动重发。',
        'value': {
            'id': 'resp_failed', 'object': 'response', 'created_at': 1797414728, 'model': TEXT_MODEL,
            'status': 'failed', 'output': [], 'error': {'code': 'server_error', 'message': 'Inference failed'},
        },
    },
}


def response_stream_example(summary, description, source, deltas=(), *, metrics=None, error=False):
    """Reuse the sampled terminal fields while keeping JSON and SSE examples independent."""
    result = copy.deepcopy(response_media['application/json']['examples'][source]['value'])
    snapshot = {**result, 'status': 'in_progress', 'output': [], 'usage': None, 'incomplete_details': None}
    snapshot.pop('completed_at', None)
    if snapshot.get('error'):
        snapshot.pop('error')
    frames = []

    def emit(kind, **fields):
        frames.append({'type': 'response.' + kind, 'sequence_number': len(frames), **fields})

    emit('created', response=snapshot)
    emit('in_progress', response=snapshot)
    if error:
        frames.append({'type': 'error', 'code': 'UNKNOWN_BACKEND_ACTIVITY', 'param': None,
                       'message': 'Response ended without confirmation', 'request_id': 'req_example'})
    else:
        if deltas:
            result['usage'].update(metrics)
            item, = result['output']
            part, = item['content']
            location = {'item_id': item['id'], 'output_index': 0, 'content_index': 0}
            emit('output_item.added', output_index=0, item={**item, 'status': 'in_progress', 'content': []})
            emit('content_part.added', **location, part={**part, 'text': '', 'logprobs': []})
            for delta in deltas:
                emit('output_text.delta', **location, delta=delta, logprobs=[])
            emit('output_text.done', **location, text=part['text'], logprobs=[])
            emit('content_part.done', **location, part=part)
            emit('output_item.done', output_index=0, item=item)
        emit(result['status'], response=result)
    value = ''.join('event: ' + f['type'] + '\ndata: ' + json.dumps(f, ensure_ascii=False, separators=(',', ':'))
                    + '\n\n' for f in frames)
    return {'summary': summary, 'description': description, 'value': value}


response_media['text/event-stream'] = {
    'schema': {'type': 'string', 'description': (
        'SSE 事件以空行分隔。event 为事件名，data 为 JSON 对象，其结构见 x-sse-data-schema。'
        '增量事件的 delta、索引和序号可能缺失。完整正文以 response.completed 中的 response.output 为准。'
        '收到 response.completed、response.incomplete、response.failed 或 error 时停止读取。无需等待 [DONE]。'
        '终态的 response.usage 可省略或为 null。Responses 请求不支持 Chat 的 stream_options 参数。')},
    'x-sse-data-schema': ref('ResponseStreamEvent'),
    'examples': {
        'textCompletedStream': response_stream_example(
            f'{TEXT_MODEL} 文本生成完成', '对应 textStream 请求。拼接两次增量得到 42。终态的正文 logprobs 为 null。',
            'textCompleted', ['4', '2'],
            metrics={'time_to_first_token_ms': 10, 'time_per_output_token_ms': 39, 'tokens_per_second': 25.64}),
        'visionCompletedStream': response_stream_example(
            f'{VISION_CHAT_MODEL} 文本生成完成', '对应 stream 请求。累计用量和性能指标见 response.completed 的 response.usage。',
            'visionCompleted', ['4', '2'],
            metrics={'time_to_first_token_ms': 9, 'time_per_output_token_ms': 57.5, 'tokens_per_second': 17.39}),
        'visionJsonObjectStream': response_stream_example(
            f'{VISION_CHAT_MODEL} 双图输入，流式返回 JSON 对象', '使用 visionJsonObject 请求并添加 stream=true。收到 response.completed 后解析拼接的正文。',
            'visionJsonObjectCompleted', ['{"', 'first', '":"', 'blue', '","', 'second', '":"', 'red', '"}'],
            metrics={'time_to_first_token_ms': 9, 'time_per_output_token_ms': 24.44, 'tokens_per_second': 40.91}),
        'visionJsonSchemaStream': response_stream_example(
            f'{VISION_CHAT_MODEL} 双图结构化输出完成', '对应 visionSchemaStream 请求。按顺序拼接 12 条增量，收到 response.completed 后再解析 JSON。',
            'visionJsonSchemaCompleted', ['{"', 'first', '":', ' "', 'blue', '",', ' "', 'second', '":', ' "', 'red', '"}'],
            metrics={'time_to_first_token_ms': 12, 'time_per_output_token_ms': 22.08, 'tokens_per_second': 45.28}),
        'incompleteStream': response_stream_example(
            f'{VISION_CHAT_MODEL} 双图结构化输出截断', '将 visionSchemaStream 的 max_output_tokens 改为 1。截断后仍收到 .done，正文无法解析。发送 response.incomplete 前已写入一笔收据。',
            'incomplete', ['{"'],
            metrics={'time_to_first_token_ms': 7, 'time_per_output_token_ms': 0, 'tokens_per_second': 0}),
        'failedStream': response_stream_example(
            f'{TEXT_MODEL} 上游确认生成失败', '模拟示例。HTTP 200 后以 response.failed 结束，错误详情见 response.error。', 'failed'),
        'errorStream': response_stream_example(
            f'{TEXT_MODEL} 开流后无法确认终态', '模拟示例。上游提前断流，MaaS 返回带 request_id 的 error 事件。', 'textCompleted', error=True),
    },
}

# 3. /maas/v1/artifacts POST
upload_body = {
    'required': True,
    'description': '原始非空字节，不是 JSON 对象、base64 或 multipart。文件默认最多 10 MiB（10,485,760 字节）。允许的非图片 MIME 不代表 OCR 可处理。',
    'content': {
        m: {'schema': {'type': 'string', 'format': 'binary'}}
        for m in ['image/png', 'image/jpeg', 'text/plain', 'application/json', 'application/octet-stream']
    },
}
add(
    '/maas/v1/artifacts',
    'post',
    'uploadArtifact',
    '上传输入文件',
    '将原始输入字节保存到当前 project（默认保留 24 小时），返回文件 ID、字节数与 SHA256；不返回公开 URL 或 `expires_at`。\n\n'
    '- 上传接口无幂等去重，也不保证文件可通过推理阶段的格式/像素校验。',
    '文件',
    {201: json_response('文件已保存。', ref('ArtifactCreated'), copy.deepcopy(std_headers))},
    upload_body,
    codes=['400', '415', '429'],
)

# 4. /maas/v1/artifacts/{ident} GET
download_200 = json_response(
    '返回原始输入字节或任务结果 JSON。',
    {'anyOf': [ref('TaskResult'), {}], 'description': '结果为 TaskResult；上传的 application/json 输入按原始内容返回，不限于该 schema。'},
    {
        'X-Request-ID': href('XRequestId'),
        'Cache-Control': href('CacheControlNoStore'),
        'Content-Disposition': href('ContentDispositionAttachment'),
    },
)
download_200['content'].update(
    {m: {'schema': {'type': 'string', 'format': 'binary'}} for m in ['image/png', 'image/jpeg', 'text/plain', 'application/octet-stream']}
)
add(
    '/maas/v1/artifacts/{ident}',
    'get',
    'downloadArtifact',
    '下载输入或结果文件',
    '下载同 project 且未过期的输入文件或结果 JSON。文件过期或已被清理返回 `410/RESULT_EXPIRED`，跨 project 或不存在返回 `404`。\n\n'
    '结果 JSON 包含 `outputs`、执行版本、尝试编号以及最终计量收据。历史结果文件按保存时的内容返回，可能含旧任务计数字段 `usage`。',
    '文件',
    {200: download_200},
    params=[pref('ArtifactIdent')],
    codes=['404', '410'],
)

# 5. /maas/v1/tasks POST
add(
    '/maas/v1/tasks',
    'post',
    'createTask',
    '提交异步任务',
    '统一异步任务受理入口，按 `model` 校验输入与参数；新任务返回 `202`，幂等复用返回 `200`（受理仅表示入队；维护暂停期间仍可能入队，等待队列满返回 `429` 且不创建任务）。\n\n'
    '### 模型与输入规则\n'
    '- **通用文字识别（`PP-OCRv4` / `ocr.default`）**：`input.image` 支持 `artifact_id`、`image_base64`（严格 PNG/JPEG 裸 base64 或 data URL）或公开 `image_url` 三选一（保留旧 `data_url`/`url` 弃用别名，不可混用）。`image_url` 在返回 `202` 前同步抓取（10 秒超时、限公网 80/443 无重定向、并发全局 4 / 每 project 4，满额 `429/IMAGE_FETCH_CAPACITY`），同键抓取中返回 `409/IDEMPOTENCY_IN_PROGRESS`。所有输入方式的 JSON 请求体默认最多 20 MiB。Base64 解码后或从 URL 下载的 PNG/JPEG 文件默认最多 10 MiB，图片宽 × 高最多 20,000,000 像素。`parameters` 支持 `return_boxes`。\n\n'
    '### 调用与重试注意事项\n'
    f'- `max_attempts` {max_attempts_note}\n'
    '- 每次新业务操作请生成新的 `Idempotency-Key`，重试沿用原键与原请求体；不得对完成状态不明的请求换键重发。\n'
    '- 若 `Accept` 包含 `text/html`，仅表示网关代理在 `413`/`504` 时可能返回 HTML；客户端应先检查 HTTP 状态码与 `Content-Type`。',
    '异步任务',
    {
        202: json_response('新任务已受理。', ref('TaskResponse'), copy.deepcopy(task_created_headers)),
        200: json_response('返回已有幂等任务的当前状态。', ref('TaskResponse'), copy.deepcopy(task_created_headers)),
    },
    jsonbody('TaskCreate'),
    params=[pref('IdempotencyKeyRequired')],
    codes=['400', '404', '408', '409', '415', '429'],
    overrides={'400': 'BadRequestIdempotency'},
)
P['/maas/v1/tasks']['post']['responses']['409'] = json_response(
    ERROR_RESPONSES['ConflictIdempotency'][1],
    ref('ApiError'),
    {'X-Request-ID': href('XRequestId')},
)
P['/maas/v1/tasks']['post']['responses']['422'] = json_response(
    ERROR_RESPONSES['UnprocessableEntity'][1],
    ref('ApiError'),
    {'X-Request-ID': href('XRequestId')},
)

S['TaskCreate']['examples'] = [ref_example, inline_example, url_example]
P['/maas/v1/tasks']['post']['requestBody']['content']['application/json']['examples'] = {
    'artifactReference': {
        'summary': '通用文字识别 · PP-OCRv4 已上传图片',
        'description': '先通过 POST /maas/v1/artifacts 上传图片，将 art_REPLACE_WITH_UPLOADED_ID 替换为真实返回 ID。',
        'value': ref_example,
    },
    'inlineBase64': {
        'summary': '通用文字识别 · PP-OCRv4 内嵌 PNG',
        'description': '有效 4×3 白色 PNG 示例；实际调用请替换为业务图片完整 base64 或 data URL。',
        'value': inline_example,
    },
    'remoteImageUrl': {
        'summary': '通用文字识别 · PP-OCRv4 公网图片 URL',
        'description': '替换为服务端可直连下载的公开 HTTP(S) PNG/JPEG 地址（80/443 端口、无重定向/私网/鉴权）。',
        'value': url_example,
    },
}

inline_curl = (
    '# 设置 MAAS_BASE_URL、MAAS_API_KEY；同次重试保持原幂等键与原 JSON。\n'
    'IDEMPOTENCY_KEY="$(python3 -c \'import uuid; print(uuid.uuid4())\')"\n'
    'curl -i --request POST \\\n'
    '  --url "$MAAS_BASE_URL/maas/v1/tasks" \\\n'
    '  --header "Authorization: Bearer $MAAS_API_KEY" \\\n'
    '  --header \'Accept: application/json\' \\\n'
    '  --header \'Content-Type: application/json\' \\\n'
    '  --header "Idempotency-Key: $IDEMPOTENCY_KEY" \\\n'
    f"  --data '{json.dumps(inline_example, ensure_ascii=False, indent=2)}'\n"
)
ref_curl = inline_curl[:inline_curl.index('  --data ')] + "  --data '" + json.dumps(ref_example, ensure_ascii=False, indent=2) + "'\n"
url_curl = inline_curl[:inline_curl.index('  --data ')] + "  --data '" + json.dumps(url_example, ensure_ascii=False, indent=2) + "'\n"
P['/maas/v1/tasks']['post']['x-codeSamples'] = [
    {'lang': 'Shell', 'label': 'curl：已上传图片引用', 'source': ref_curl},
    {'lang': 'Shell', 'label': 'curl：image_base64 内嵌图片', 'source': inline_curl},
    {'lang': 'Shell', 'label': 'curl：远程图片 URL', 'source': url_curl},
]

# 6. /maas/v1/tasks/{ident} GET
add(
    TASK_DETAIL_PATH,
    'get',
    'getTask',
    '查询任务',
    '`status` 为任务状态，`execution_state` 为最近一次尝试的后台活动状态。\n\n'
    '- 轮询时只用 `status` 判断任务是否结束。`SUCCEEDED`、`FAILED`、`CANCELLED` 为终态，其余状态继续轮询。\n'
    '- `error` 随 `status` 解读。`FAILED` 时说明任务失败原因，`RETRY_WAIT` 时可能说明上次尝试的错误，任务仍在等待重试。\n'
    '- 默认读取成功任务的内联结果。文件可读时，`result` 返回 `outputs`。文件过期或不可读时，`result` 为 `null`，`error` 给出原因，`status` 保持 `SUCCEEDED`。\n'
    '- 轮询状态时可传 `include_result=false`。此时不打开结果文件，`result` 为 `null`，查询也不会报告文件读取错误。可用 `result_artifact_id` 单独下载。\n'
    '- `status` 为 `SUCCEEDED` 后，使用 `result_artifact.status` 判断结果文件生命周期。比如 `EXPIRED` 表示任务已成功，结果文件已过期。\n'
    '- `input_artifact` 和 `result_artifact` 只根据数据库元数据描述文件生命周期，`include_result=false` 时也返回。`AVAILABLE` 表示符合下载期限和清理规则，实际可读性以读取结果为准。\n'
    '- 任务已有最终收据时，省略 `usage_type` 返回完整最终收据（`OCRUsage`，含去重 `id` 与 `tokens`），传入 `usage_type` 则按指定维度筛选；尚无最终收据时 `usage` 为 `null`（结果文件过期后仍可查询）。',
    '异步任务',
    {200: json_response('当前任务状态（需检查 status 字段判断任务是否成功）。', ref('TaskDetail'),
                        {**std_headers, 'Cache-Control': href('CacheControlNoStore')})},
    params=[pref('TaskIdent'), pref('UsageType'), pref('IncludeResult')],
    codes=['404', '422'],
    overrides={'422': 'UnprocessableEntityTaskDetail'},
)

# 7. /maas/v1/tasks/{ident}/cancel POST
add(
    '/maas/v1/tasks/{ident}/cancel',
    'post',
    'cancelTask',
    '取消或请求取消任务',
    '无需请求体。`QUEUED`/`RETRY_WAIT` 立即转为 `CANCELLED`，`RUNNING` 转为 `CANCEL_REQUESTED`，已终结任务保持原终态；重复调用幂等，不保证立即终止已在执行的 GPU 活动。',
    '异步任务',
    {200: json_response('更新后或已有的任务状态。', ref('TaskResponse'), copy.deepcopy(std_headers))},
    params=[pref('TaskIdent')],
    codes=['404'],
)
P['/maas/v1/tasks/{ident}/cancel']['post']['responses']['200']['content']['application/json']['examples'] = {
    'queuedCancelled': {
        'summary': '取消尚未开始执行的排队任务',
        'description': '示例任务尚未被领取，收到取消请求后从 QUEUED 变为终态 CANCELLED。',
        'value': {
            'id': 'task_00000000000040008000000000000001',
            'model': 'ocr.default',
            'revision': 'ocr-registry-r1',
            'attempts': 0,
            'result_artifact_id': None,
            'deadline': '2026-11-02T10:00:00Z',
            'created_at': '2026-11-02T09:58:00Z',
            'updated_at': '2026-11-02T09:58:01Z',
            'status': 'CANCELLED',
            'error': None,
        },
    },
}

# 8. /maas/v1/models GET
detail_dir = ROOT / 'docs/framework/examples/model-detail'
detail_examples = {
    key: {'summary': summary, 'value': json.loads((detail_dir / filename).read_text())}
    for key, summary, filename in (
        ('qwen4', '多模态生成，支持流式输出', 'qwen4.json'),
        ('ppOCRv4', '单图文字识别，支持同步及异步调用', 'pp-ocrv4.json'),
    )
}
listed_examples = {
    example['value']['id']: {key: example['value'][key] for key in S['ListedModel']['properties']}
    for example in detail_examples.values()
}
add(
    '/maas/v1/models',
    'get',
    'listModels',
    '列出可见模型',
    '返回当前凭据已获授权且上游可见的公开模型列表，按对外模型 ID 排序。无匹配项时 `data` 为空数组。'
    '模型可见不保证推理可用。\n\n'
    '列表仅展示对外模型 ID。例如，`PP-OCRv4` 和兼容名 `ocr.default` 共用授权，列表中只显示 `PP-OCRv4`。',
    '模型能力',
    {
        200: json_response(
            'OpenAI 兼容模型列表。',
            ref('ModelList'),
            {'X-Request-ID': href('XRequestId'), 'Cache-Control': href('CacheControlNoStore')},
        )
    },
)
P['/maas/v1/models']['get']['responses']['200']['content']['application/json']['examples'] = {
    'authorizedModels': {
        'summary': '已获授权的公开模型示例',
        'description': '示例 ID 和时间仅作说明。列表取决于调用凭据的授权范围和上游当时可见的模型。',
        'value': {
            'object': 'list',
            'data': [
                listed_examples.get(name, {'id': name, 'object': 'model', 'created': 1796356588, 'owned_by': 'gpustack'})
                for name in sorted(('PP-OCRv4', TEXT_MODEL, *LISTED_VISION_MODELS))
            ],
        },
    },
}

detail_path = '/maas/v1/models/{model_id}'
detail_headers = {**std_headers, 'Cache-Control': href('CacheControlNoStore')}
detail_success = json_response('单个模型及其调用方式。', ref('ModelDetail'), detail_headers.copy())
detail_success['content']['application/json']['examples'] = detail_examples
add(
    detail_path, 'get', 'getModel', '查询单个模型的调用方式、参数与限制',
    '使用列表中的 ID 或已公开的兼容名查询。响应的 id 是推理请求应填写的标准模型名。'
    '不接受请求体和查询参数。查询不执行推理，也不预留容量。\n\n'
    '**详情返回 200 不保证推理可用。** 模型目录和执行额度分别更新。模型刚启动时，同步推理可能返回 `503 CAPACITY_UNAVAILABLE`，'
    '并发已满时可能返回 `429 SYNC_CAPACITY`。请按推理接口的错误码和重试规则处理，无需轮询详情。\n\n'
    '每次查询核验当前凭据的权限和模型可见性。id、object、created 和 owned_by 与同一状态下的列表项一致。'
    '调用参数和限制来自当前发布版本的能力快照。平台升级时可在原 ID 下更新快照。\n\n'
    'endpoints 的每个键都是完整 POST 路径。字段名中的点号表示嵌套属性。'
    '例如 text.format 表示 text 对象中的 format 属性。限制和选项按模型及入口返回，请忽略未知扩展。'
    '非法路径或查询参数可能被入口提前拒绝并返回非 JSON 的 404 或 400。',
    '模型能力', {200: detail_success},
    params=[{
        'in': 'path', 'name': 'model_id', 'required': True,
        'description': '区分大小写，使用一个完整的对外模型 ID 或兼容名。',
        'schema': {'type': 'string', 'pattern': f'^{MODEL_ID_PATTERN}$', 'minLength': 1, 'maxLength': 128},
        'example': VISION_CHAT_MODEL,
    }],
)
detail_responses = P[detail_path]['get']['responses']
# Timeouts while checking the upstream directory or authorization are reported as 503.
del detail_responses['504']
for code, description in {
    '401': 'UNAUTHENTICATED，凭据缺失、无效或未登记。',
    '403': 'AUTH_DENIED 或 AUTH_REVOKED，凭据认证被拒绝或绑定已撤销。',
    '404': 'MODEL_NOT_FOUND，模型未登记、上游目录尚未列出该模型或当前凭据不可见。',
    '422': 'INPUT_INVALID，名称非法、包含查询参数或携带请求体。',
    '503': 'AUTH_UNAVAILABLE 或 MODELS_UNAVAILABLE 可退避重试。BINDING_INVALID 或 MODEL_CATALOG_INVALID 请联系管理员。'
           'SERVICE_UNAVAILABLE 返回 retryable=false，不要自动重发。',
}.items():
    detail_responses[code] = json_response(description, ref('ApiError'), detail_headers.copy())
detail_responses['404']['content']['application/json']['example'] = {
    'error': {'code': 'MODEL_NOT_FOUND', 'message': 'Model not found', 'retryable': False, 'request_id': 'req_example'}
}

# 9. /maas/v1/usages GET
usage_summary_schemas = [
    obj({'successful_images': {'type': 'integer', 'minimum': 0}}, ['successful_images'], additionalProperties=False),
    obj(
        {
            'input_tokens': {'type': 'integer', 'minimum': 0},
            'output_tokens': {'type': 'integer', 'minimum': 0},
        },
        ['input_tokens', 'output_tokens'],
        additionalProperties=False,
    ),
]
S['TaskDetail']['properties']['usage'] = {'oneOf': [ref('OCRUsage'), *usage_summary_schemas, {'type': 'null'}]}
S['UsageList'] = obj(
    {
        'items': {
            'type': 'array',
            'items': {'oneOf': [ref('OCRUsage'), ref('TextChatUsage')]},
            'description': '按入账时间与计量 ID 升序（created_at ASC, id ASC）返回的最终收据列表。',
        },
        'next_cursor': {
            'anyOf': [{'type': 'string'}, {'type': 'null'}],
            'description': '下一页不透明游标；已到末尾时为 null。翻页须保持原过滤条件不变并原样回传。',
        },
        'has_more': {
            'type': 'boolean',
            'description': '是否仍有更多未返回记录。',
        },
    },
    ['items', 'next_cursor', 'has_more'],
    description='按时间范围与游标分页返回的最终用量收据列表。',
    additionalProperties=False,
)

add(
    '/maas/v1/usages',
    'get',
    'listUsages',
    '分页查询最终用量收据',
    '按入账时间与计量 ID 升序（`created_at ASC, id ASC`）分页返回当前 `project` 下的最终成功用量收据（同时包含异步任务与同步调用）。\n\n'
    '- 时间窗口 `[start_time, end_time)` 使用账本行的创建时间，该时间不单独返回。收据构造时间 `recorded_at` 可能与它跨日。'
    '不要再用 `recorded_at` 过滤拉取结果。并发事务可能晚提交，单次遍历可能漏项。请重叠拉取相邻时段并按收据 `id` 去重，再按约定账期归集。\n'
    '- `source_type` 可筛选 `task` / `sync`，`model` 支持对外模型名与规范逻辑名。\n'
    '- 建议使用分工：业务轮询状态/结果请读 `GET /maas/v1/tasks/{ident}`；已知 `task_id` 单独拉收据请查 `GET /maas/v1/tasks/{ident}/usage`；已知收据 `id`（含同步 `X-Usage-ID`）点查请用 `GET /maas/v1/usages/{ident}`；定时全量对账或补齐同步断连遗漏请用本接口。',
    '计量',
    {200: json_response('分页最终用量收据列表。', ref('UsageList'), copy.deepcopy(usage_headers))},
    params=[
        pref('UsageStartTime'),
        pref('UsageEndTime'),
        pref('UsageSourceType'),
        pref('UsageModel'),
        pref('UsageLimit'),
        pref('UsageCursor'),
    ],
    overrides={'422': 'UnprocessableEntityUsageList'},
)

# 10. /maas/v1/usages/{ident} GET
add(
    '/maas/v1/usages/{ident}',
    'get',
    'getUsage',
    '查询最终用量收据',
    '使用同步响应头 `X-Usage-ID` 或异步结果中的 `metering.id` 查询同 `project` 的唯一最终成功用量收据（独立于结果文件 TTL 长期保存）。\n\n'
    f'- 本接口返回完整最终收据。{GENERATION_MODELS} 的 Chat 与 Responses 共用 `TextChatUsage`，其用量只包含 `tokens`。`tokens.status` 区分上游已上报与用量不可用。\n'
    '- 不存在或跨 `project` 不可见时返回 `404/USAGE_NOT_AVAILABLE`。\n'
    '- 建议使用分工：已知收据 ID（特别是同步调用拿到的 `X-Usage-ID`）用本接口；已知任务 ID 直接取收据用 `GET /maas/v1/tasks/{ident}/usage`；轮询任务状态或需要 `usage_type` 单维度摘要时用 `GET /maas/v1/tasks/{ident}`；按时间窗口对账用 `GET /maas/v1/usages`。',
    '计量',
    {200: json_response('最终成功用量事实。', {'oneOf': [ref('OCRUsage'), ref('TextChatUsage')]}, copy.deepcopy(usage_headers))},
    params=[pref('UsageIdent')],
    codes=['404'],
    overrides={'404': 'NotFoundUsage'},
)

# 11. /maas/v1/tasks/{ident}/usage GET
add(
    '/maas/v1/tasks/{ident}/usage',
    'get',
    'getTaskUsage',
    '按任务查询最终用量',
    '按任务 ID 直接查询唯一的最终成功用量收据（无需先下载结果文件；文件过期不删除收据）。\n\n'
    '- 本接口始终返回完整最终收据（`OCRUsage`），不支持 `usage_type` 或其他查询参数。\n'
    '- 任务不存在或跨 `project` 不可见时返回 `404/NOT_FOUND`；任务存在但尚无最终收据（排队中、执行中、失败、已取消或历史旧任务）时返回 `404/USAGE_NOT_AVAILABLE`。\n'
    '- 建议使用分工：轮询任务状态/结果（含 `?usage_type=` 筛选）请用 `GET /maas/v1/tasks/{ident}`；独立计费服务已知 `task_id` 单独拉取最终收据请用本接口；已知 `X-Usage-ID` 或收据 `id` 请用 `GET /maas/v1/usages/{ident}`。',
    '计量',
    {200: json_response('此任务唯一的最终成功用量收据。', {'oneOf': [ref('OCRUsage')]}, copy.deepcopy(usage_headers))},
    params=[pref('TaskIdent')],
    codes=['404'],
    overrides={'404': 'NotFoundTaskUsage'},
)

# Attach sanitized real response captures where they accurately reflect current contract.
real_file = ROOT / 'docs/api/examples/real-responses-20261102.json'
if real_file.exists():
    real = json.loads(real_file.read_text())['responses']
    real['resultArtifact']['body'].pop('usage', None)
    capture_note = '脱敏真实验收响应（节点标识已脱敏；ID 与时间为历史测试值，不可直接复用）。'

    def add_real(path, method, status, key, label, summary):
        media = P[path][method]['responses'][str(status)]['content']['application/json']
        media.pop('example', None)
        body = copy.deepcopy(real[key]['body'])
        description = capture_note
        if key == 'resultArtifact':
            description += ' 已按当前结果文件格式整理。'
        if method == 'post' and status in (200, 202) and path in ('/maas/v1/tasks', '/maas/v1/tasks/{ident}/cancel'):
            body['status'] = body.pop('state')
            code = body.pop('error_code')
            assert code is None
            body['error'] = None
            description += ' 已按当前任务响应字段整理。'
        if path == '/maas/v1/tasks/{ident}' and method == 'get':
            description += ' 文件生命周期元数据为演示值。'
            body = {
                **body,
                'execution_state': 'COMPLETED',
                'usage': copy.deepcopy(real['getUsage']['body']),
                'result': real['resultArtifact']['body']['outputs'],
                'error': None,
                'input_artifact': {
                    'id': 'art_input_example',
                    'expires_at': '2026-11-03T09:58:03Z',
                    'deleted_at': None,
                    'status': 'AVAILABLE',
                },
                'result_artifact': {
                    'id': body['result_artifact_id'],
                    'expires_at': '2026-11-03T09:58:04Z',
                    'deleted_at': None,
                    'status': 'AVAILABLE',
                },
            }
            body['status'] = body.pop('state')
            del body['error_code']
        media.setdefault('examples', {})[label] = {'summary': summary, 'description': description, 'value': body}

    captures = [
        ('/maas/v1/chat/completions', 'post', 200, 'chatOCR', 'realChatOCR', '真实 Chat OCR 成功（content 为 JSON 字符串）'),
        ('/maas/v1/artifacts', 'post', 201, 'uploadArtifact', 'realUpload', '真实图片上传响应'),
        ('/maas/v1/artifacts/{ident}', 'get', 200, 'resultArtifact', 'realOCRResult', '真实 OCR 结果文件及计量'),
        ('/maas/v1/tasks', 'post', 202, 'createTaskInline', 'realInlineAccepted', '真实 image_base64 受理'),
        ('/maas/v1/tasks', 'post', 202, 'createTaskRemote', 'realURLAccepted', '真实公网 image_url 下载后受理'),
        ('/maas/v1/tasks', 'post', 202, 'createTaskReference', 'realReferenceAccepted', '真实 artifact_id 受理'),
        ('/maas/v1/tasks', 'post', 200, 'idempotentTask', 'realIdempotent', '真实幂等复用已成功任务'),
        ('/maas/v1/tasks', 'post', 409, 'idempotencyConflict', 'realConflict', '真实同键不同内容冲突'),
        ('/maas/v1/tasks', 'post', 422, 'sourceConflict', 'realSourceConflict', '真实图片来源互斥错误'),
        ('/maas/v1/tasks', 'post', 422, 'privateURL', 'realBlockedURL', '真实私网图片 URL 拒绝'),
        ('/maas/v1/tasks/{ident}', 'get', 200, 'getTask', 'defaultReceipt', '缺省（省略 usage_type，返回完整最终收据）'),
        ('/maas/v1/tasks/{ident}/cancel', 'post', 200, 'cancelCompletedTask', 'realAlreadySucceeded', '真实取消已成功任务（终态保持 SUCCEEDED）'),
        ('/maas/v1/usages/{ident}', 'get', 200, 'getUsage', 'realAsyncUsage', '真实异步用量（PP-OCRv4 tokens 不可用）'),
        ('/maas/v1/usages/{ident}', 'get', 200, 'syncUsage', 'realSyncUsage', '真实同步用量（PP-OCRv4 tokens 不可用）'),
        ('/maas/v1/tasks/{ident}/usage', 'get', 200, 'taskUsage', 'realTaskUsage', '真实按任务查询用量'),
    ]
    for item in captures:
        add_real(*item)

    task_examples = P['/maas/v1/tasks/{ident}']['get']['responses']['200']['content']['application/json']['examples']
    task_detail = task_examples['defaultReceipt']['value']
    task_examples['images'] = {
        'summary': 'usage_type=images（按图片计量）',
        'value': {**task_detail, 'usage': {'successful_images': 1}},
    }
    task_examples['expiredResultMetadata'] = {
        'summary': 'include_result=false 查询已过期的结果（示例）',
        'value': {
            **task_detail,
            'result': None,
            'input_artifact': {**task_detail['input_artifact'], 'status': 'EXPIRED'},
            'result_artifact': {**task_detail['result_artifact'], 'status': 'EXPIRED'},
        },
    }

    S['OCRUsage']['examples'] = [real['getUsage']['body'], real['syncUsage']['body']]
    S['ArtifactCreated']['examples'] = [real['uploadArtifact']['body']]
    S['TaskResult']['examples'] = [real['resultArtifact']['body']]
    S['OCRResult']['examples'] = [real['resultArtifact']['body']['outputs']]
    S['TaskView']['examples'] = [real['getTask']['body']]
    S['TokenUsage']['examples'] = [real['getUsage']['body']['tokens']]

    P['/maas/v1/usages']['get']['responses']['200']['content']['application/json']['examples'] = {
        'usagePage': {
            'summary': '分页查询异步与同步收据列表',
            'description': '按 (created_at ASC, id ASC) 返回本页收据；示例值为脱敏历史数据。',
            'value': {
                'items': [real['getUsage']['body'], real['syncUsage']['body']],
                'next_cursor': None,
                'has_more': False,
            },
        }
    }

token_receipt_example = {
    'id': 'usage_sync_example', 'source_type': 'sync', 'source_id': 'example', 'status': 'final',
    'model': TEXT_MODEL, 'revision': 'example-revision', 'recorded_at': '2026-12-15T08:00:00Z',
    'tokens': {'status': 'available', 'input_tokens': 27, 'output_tokens': 3,
               'source': 'upstream_reported', 'reason': None},
}
usage_media = P['/maas/v1/usages/{ident}']['get']['responses']['200']['content']['application/json']
usage_media.setdefault('examples', {})['syncTokens'] = {
    'summary': f'{TEXT_MODEL} 的 Responses 或 Chat 同步收据', 'value': token_receipt_example}

# Only the new lookup relates a caller's request ID to synchronous executions.
S['UsageRequestItem'] = obj({
    'source_type': {'const': 'sync'},
    'model': {'type': ['string', 'null'], 'description': '与收据相同的模型名。来源缺失时为 null。'},
    'created_at': {'type': 'string', 'format': 'date-time', 'description': '此次执行与请求号建立关联的 UTC 时间，仅供核查。'},
    'status': {
        'type': 'string', 'enum': ['pending', 'final', 'no_usage', 'unknown'],
        'description': 'pending 等待结果，final 已有收据，no_usage 已确认不出收据，unknown 结果或计量依据不明确。',
    },
    'usage': {
        'oneOf': [ref('OCRUsage'), ref('TextChatUsage'), {'type': 'null'}],
        'description': '仅 final 有完整同步收据。按 usage.id 去重，tokens.status=unavailable 时不能按零用量结算。',
    },
}, ['source_type', 'model', 'created_at', 'status', 'usage'], additionalProperties=False)
S['UsageRequestItem'].update({
    'if': {'properties': {'status': {'const': 'final'}}},
    'then': {'properties': {'usage': {'type': 'object', 'properties': {'source_type': {'const': 'sync'}}},
                            'model': {'type': 'string'}}},
    'else': {'properties': {'usage': {'type': 'null'}}},
})
S['UsageRequestPage'] = copy.deepcopy(S['UsageList'])
S['UsageRequestPage']['description'] = '项目内同一请求号关联的同步执行，按关联行号升序分页。'
S['UsageRequestPage']['properties']['items'] = {'type': 'array', 'items': ref('UsageRequestItem')}
usage_request_path = '/maas/v1/usage-requests/{request_id}'
add(
    usage_request_path, 'get', 'getUsageRequest', '按调用方请求号查询同步计量状态与收据',
    '使用同步 Chat 或 Responses 的请求头 `X-Request-ID` 原值。仅查询当前项目在启用关联后受理的同步执行，含流式和同步单图 OCR。'
    '不返回异步任务，即使快捷 OCR 曾用同号作为幂等键。\n\n'
    '- 同号的每次执行各占一项。仅 `final` 返回完整收据。`pending` 可稍后重查，`unknown` 需核查，不能自动重发。\n'
    '- 只接受 `limit` 和 `cursor`。游标绑定项目和请求号，有效游标后无记录返回 200 空页。'
    '较早的关联可能晚提交，状态也可能更新，刷新请从首页重查。批量对账用 `GET /maas/v1/usages`。\n'
    '- 首页查无关联不能证明未执行。请求号会出现在 URL 路径中，代理可能记录该路径。请勿查询含敏感信息的值。',
    '计量', {200: json_response('按请求号分页返回同步计量状态。', ref('UsageRequestPage'), usage_headers.copy())},
    params=[pref('UsageRequestId'), pref('UsageLimit'), pref('UsageCursor')],
)
request_responses = P[usage_request_path]['get']['responses']
for code, description in {
    '400': '入口拒绝非法查询参数。',
    '401': ERROR_RESPONSES['Unauthorized'][1],
    '403': ERROR_RESPONSES['Forbidden'][1],
    '404': 'NOT_FOUND，首页没有可见关联，包含跨项目查询。入口也可能直接拒绝非规范路径或错误方法。',
    '422': 'INPUT_INVALID，请求号格式非法、参数未知或重复、limit 越界、游标无效或与项目或请求号不符。',
    '502': '入口无法取得上游响应。',
    '503': '鉴权依赖或服务暂时不可用。仅按错误提示重试查询，切勿重发原推理。',
    '504': '入口等待上游超时。',
}.items():
    content = {}
    if code in ('401', '403', '404', '422', '503'):
        content['application/json'] = {'schema': ref('ApiError')}
    if code in ('400', '404', '502', '503', '504'):
        content['text/html'] = {'schema': {'type': 'string'}}
    request_responses[code] = {'description': description, 'headers': usage_headers.copy(), 'content': content}
request_responses['200']['content']['application/json']['examples'] = {
    'sameRequestId': {
        'summary': '同号两次同步调用，第一笔已有收据，第二笔等待结果',
        'value': {
            'items': [
                {'source_type': 'sync', 'model': TEXT_MODEL, 'created_at': '2026-12-15T07:59:55Z',
                 'status': 'final', 'usage': copy.deepcopy(token_receipt_example)},
                {'source_type': 'sync', 'model': VISION_CHAT_MODEL, 'created_at': '2026-12-15T08:00:02Z',
                 'status': 'pending', 'usage': None},
            ],
            'has_more': False, 'next_cursor': None,
        },
    },
    'emptyPage': {
        'summary': '有效游标之后无更多记录',
        'value': {'items': [], 'has_more': False, 'next_cursor': None},
    },
}

doc = {
    'openapi': '3.1.0',
    'info': {
        'title': 'Cybercafe MaaS 推理 API',
        'version': '2026-12-23',
        'description': (
            '## 按任务选择模型和示例\n\n'
            '先调用 `GET /maas/v1/models` 查看已授权的模型，再用 `GET /maas/v1/models/{model_id}` 查询可用入口、参数和限制。\n\n'
            '以下路径省略了 `/maas/v1` 前缀。模型名和兼容名共用同一授权。'
            f'下文的生成模型为 {GENERATION_MODELS}。请求时将对应的完整 ID 填入 `model`。\n\n'
            '文本和多模态生成的响应示例用于说明字段和读取方式，标识、时间、用量、性能数据和分片仅作示意。\n\n'
            f'### 多模态生成 · {VISION_NAMES}\n\n'
            '两个接口都支持多图输入，按指定格式生成 JSON。每次请求最多支持 60 张图片，'
            '所有图片经 Base64 解码后的文件大小合计不能超过 10 MiB。双图示例依次使用蓝色和红色图片。\n\n'
            '- `POST /responses` 选 `visionSchema` 查看多图输入示例，选 `stream` 查看流式生成文本的示例。\n'
            '- `POST /chat/completions` 选 `visionChat` 一次性返回 JSON，选 `visionChatStream` 分段返回 JSON。单图报表选 `visionReport`，三者均有同名响应。\n\n'
            f'### 纯文本生成 · `{TEXT_MODEL}`\n\n'
            '- `POST /responses` 非流式选 `text`，流式选 `textStream`。流式输出时，收到 `response.completed` 表示成功。\n'
            '- `POST /chat/completions` 非流式选 `textChat`，流式选 `textChatStream`。收到 `[DONE]` 表示流式输出结束。\n\n'
            '两种接口都按输入和输出 token 计量。\n\n'
            '### 通用文字识别 · `PP-OCRv4`（兼容名 `ocr.default`）\n\n'
            '- `POST /chat/completions` 同步识别单图选 `chatOCR`。确认 `choices[0].message.content` 为字符串后再解析为 JSON。\n'
            '- `POST /ocr` 异步识别选 `base64`，任务总期限为 120 秒。\n'
            '- `POST /tasks` 异步识别选 `inlineBase64`。\n\n'
            '两种异步任务成功后都从 `result.lines` 读取每行文字。\n\n'
            '### 查询异步任务\n\n'
            '调用 `GET /tasks/{ident}` 查询状态和结果。将 `{ident}` 替换为提交任务时返回的 ID。\n\n'
            '文档中的示例 ID 仅用于展示格式。实际调用时，请使用接口返回的真实 ID。\n\n'
            '## 服务地址（Server）\n\n'
            '```\n'
            f'{HTTP_SERVER_URL}\n'
            '```\n\n'
            '## 认证与隔离\n'
            '- 所有接口均使用管理员登记且已授权的 **Bearer 推理 Key**（非管理 Key）。\n'
            '- `project` 是 MaaS 的资源隔离与配额归属边界（不是 GPUStack cluster 或最终用户账号），由管理员在服务端绑定至 Bearer Key：一个 Key 唯一绑定一个 `project`，多个 Key 可共用同一 `project` 并共享其任务、文件、幂等空间及配额。\n'
            '- 调用方无需也不能在请求中指定或切换 `project`（`X-Project`、`X-User-ID` 等请求头不改变归属）；如需访问其他 `project`，请切换对应的 Bearer Key。跨 `project` 访问资源返回 `404`。\n\n'
            '## 请求体和图片限制\n\n'
            '### 1. JSON 请求体大小限制\n\n'
            '以下接口均接收 JSON，请求体默认最多 `20 MiB`（20,971,520 字节）。按整个请求体计量，包括 Base64 字符串及其他字段。\n\n'
            '```\n'
            'POST /maas/v1/chat/completions\n'
            'POST /maas/v1/responses\n'
            'POST /maas/v1/ocr\n'
            'POST /maas/v1/tasks\n'
            '```\n\n'
            '创建任务时，内嵌 Base64、传入文件 URL 或引用 `artifact_id` 均适用同一上限。通过 URL 下载或通过 ID 引用的文件另按下方文件大小限制计算。\n\n'
            '### 2. 图片大小和像素限制\n\n'
            f'- {VISION_NAMES} 的 Chat 和 Responses 逐张检查图片，宽 × 高最多 `{VISION_CHAT_MAX_PIXELS:,}` 像素。'
            '任一张超限，整次请求返回 `413 IMAGE_PIXELS`。请先缩小该图的宽高。\n'
            '- 异步任务的 PNG、JPEG 图片默认最多 `10 MiB`（10,485,760 字节），宽 × 高不得超过 `20,000,000` 像素。\n'
            '- 内嵌 Base64 按解码后的大小计算，同时须满足 JSON 请求体限制。\n'
            '- URL 按实际下载的大小计算，下载总时限为 `10 秒`。\n'
            '- 若下载超时，可用 `POST /maas/v1/artifacts` 上传图片原始字节，再通过 `artifact_id` 提交任务。\n\n'
            '## 幂等、错误处理与计量\n'
            '- 异步任务创建使用 `Idempotency-Key` 保证项目内幂等；完成状态不明的推理不得换键重发。\n'
            '- 网关代理层在 `413`/`504` 等异常时可能返回 `text/html` 错误页，客户端应先校验 HTTP 状态码与 `Content-Type`。\n'
            '- 仅任务详情 `GET /maas/v1/tasks/{ident}` 支持 `usage_type` 筛选（`images` / `tokens`）。用量列表和两个单笔查询返回完整最终收据。\n'
            '- 同步推理可传 `X-Request-ID` 供 `GET /maas/v1/usage-requests/{request_id}` 查询计量状态及收据。无号仍正常计量，同号不去重。'
        ),
    },
    'servers': [
        {
            'url': HTTP_SERVER_URL,
            'description': '受控 HTTP 业务入口。',
        },
        {
            'url': 'https://{host}:{port}',
            'description': '仅在管理员提供 HTTPS 业务地址时使用，填写实际主机名与端口并验证证书。',
            'variables': {'host': {'default': 'maas.example.com'}, 'port': {'default': '443'}},
        },
    ],
    'security': [{'BearerAuth': []}],
    'tags': [
        {'name': 'Responses', 'description': '无状态文本、多图和结构化输出。'},
        {'name': 'Chat Completions', 'description': '文本生成、多图理解或 PP-OCRv4 单图识别。'},
        {'name': '文件', 'description': '上传和下载 project 隔离的输入与结果文件。'},
        {'name': '异步任务', 'description': '受理、查询和取消持久任务。'},
        {'name': '模型能力', 'description': '查询已授权的公开模型及其调用方式。推理并发取决于可用容量。'},
        {'name': '计量', 'description': '成功处理的图片数与上游报告的 token 用量，价格与计费归下游。'},
    ],
    'paths': P,
    'components': {
        'securitySchemes': {
            'BearerAuth': {
                'type': 'http',
                'scheme': 'bearer',
                'description': (
                    '在 Swagger Authorize 或客户端中填入管理员登记的推理 Key（非管理 Key）。'
                    '该 Key 在服务端唯一决定调用方的 `project` 归属与模型权限，客户端无法通过请求头或参数覆盖 `project`。'
                    '生成 curl 后请确认包含 `Authorization: Bearer ...`，勿将真实 Key 写入文档或示例。'
                ),
            }
        },
        'headers': HEADERS,
        'parameters': PARAMETERS,
        'responses': RESPONSES,
        'schemas': S,
    },
}

out_path = ROOT / 'docs/api/openapi.json'
out_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + '\n')
print('Exported', len(doc['paths']), 'paths', sum(m in ('get', 'post') for item in doc['paths'].values() for m in item), 'operations')
