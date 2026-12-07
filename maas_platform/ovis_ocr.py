"""Single-image OvisOCR3 multimodal profile over the existing GPUStack transport."""
import json
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr, field_validator, model_validator

from .errors import ServiceError
from .metering import tokens_from_response
from .ocr_connector import ImageReference, InlineImage, OCRAdapter, URLImage


DEFAULT_MAX_TOKENS = 4096
MAX_OUTPUT_TOKENS = 8192
MAX_PROMPT_CHARS = 8000
MAX_JSON_SCHEMA_BYTES = 16384

PLAIN_OCR_PROMPT = (
    'Read all the text in the image. Directly output the content.\n\n'
    'Rules:\n'
    '1. Preserve the original text exactly without translation, paraphrasing, correction, or completion.\n'
    '2. Follow the natural human reading order.\n'
    '3. Output plain text only. Use spaces and line breaks only to preserve text separation and reading order.\n'
    '4. Do not output Markdown, HTML, JSON, bounding boxes, category labels, explanations, or code fences.'
)


class TextResponseFormat(BaseModel):
    model_config = ConfigDict(extra='forbid')
    type: Literal['text']


class JsonObjectResponseFormat(BaseModel):
    model_config = ConfigDict(extra='forbid')
    type: Literal['json_object']


class JsonSchemaSpec(BaseModel):
    model_config = ConfigDict(extra='forbid', populate_by_name=True)
    name: StrictStr = Field(min_length=1, max_length=64)
    schema_: dict[str, Any] = Field(alias='schema')
    strict: StrictBool | None = None
    description: StrictStr | None = Field(default=None, max_length=512)

    @field_validator('name')
    @classmethod
    def check_name(cls, value: str) -> str:
        if not value.strip():
            raise ValueError('Schema name must not be blank')
        return value

    @model_validator(mode='after')
    def check_schema_bounds(self) -> 'JsonSchemaSpec':
        if not self.schema_:
            raise ValueError('JSON schema must not be empty')
        try:
            encoded = json.dumps(
                self.model_dump(by_alias=True, exclude_none=True),
                ensure_ascii=False,
                separators=(',', ':'),
                allow_nan=False,
            ).encode('utf-8')
        except (TypeError, ValueError) as exc:
            raise ValueError('JSON schema must be valid finite JSON') from exc
        if len(encoded) > MAX_JSON_SCHEMA_BYTES:
            raise ValueError(f'json_schema exceeds {MAX_JSON_SCHEMA_BYTES} bytes')
        return self


class JsonSchemaResponseFormat(BaseModel):
    model_config = ConfigDict(extra='forbid')
    type: Literal['json_schema']
    json_schema: JsonSchemaSpec


OvisResponseFormat = Annotated[
    TextResponseFormat | JsonObjectResponseFormat | JsonSchemaResponseFormat,
    Field(discriminator='type'),
]


class OvisOCRInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    image: ImageReference | InlineImage | URLImage
    prompt: StrictStr | None = Field(default=None, min_length=1, max_length=MAX_PROMPT_CHARS)

    @field_validator('prompt')
    @classmethod
    def check_prompt(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError('Prompt must not be blank')
        return value


class OvisOCRParameters(BaseModel):
    model_config = ConfigDict(extra='forbid')
    max_tokens: StrictInt = Field(default=DEFAULT_MAX_TOKENS, ge=1, le=MAX_OUTPUT_TOKENS)
    temperature: Annotated[StrictInt, Field(ge=0, le=1)] | Annotated[StrictFloat, Field(ge=0, le=1, allow_inf_nan=False)] = 0.0
    response_format: OvisResponseFormat | None = None


class OvisOCRAdapter(OCRAdapter):
    input_schema = OvisOCRInput
    parameter_schema = OvisOCRParameters

    def validate(self, payload, parameters):
        inp = self.input_schema.model_validate(payload).model_dump(exclude_none=True)
        params = self.parameter_schema.model_validate(parameters).model_dump(
            by_alias=True, exclude_defaults=True, exclude_none=True
        )
        return inp, params, inp['image'].get('artifact_id')

    def _prepare(self, ctx):
        # recovery.probe_async_ocr builds a minimal task dict without an 'input' key.
        task_input = ctx.task.get('input') or {}
        params = ctx.task.get('parameters') or {}
        prompt = task_input.get('prompt') or PLAIN_OCR_PROMPT
        max_tokens = params.get('max_tokens', DEFAULT_MAX_TOKENS)
        temperature = params.get('temperature', 0.0)
        body = {
            'model': ctx.model['upstream_model'],
            'stream': False,
            'temperature': temperature,
            'max_completion_tokens': max_tokens,
            'chat_template_kwargs': {'enable_thinking': False},
            'messages': [{'role': 'user', 'content': [
                self._image_part(ctx), {'type': 'text', 'text': prompt}]}],
        }
        if 'response_format' in params:
            body['response_format'] = params['response_format']
        return json.dumps(body).encode(), None

    def _decode(self, ctx, raw, metadata):
        ctx.check()
        try:
            envelope = json.loads(raw)
            choice, = envelope['choices']
            text = choice['message']['content']
            if choice.get('finish_reason') != 'stop' or not isinstance(text, str):
                raise ValueError('Incomplete text result')
        except (ValueError, KeyError, TypeError, AttributeError):
            raise ServiceError('OUTPUT_INVALID', 'OvisOCR3 returned an incomplete or invalid text result', 502) from None
        ctx.metering_tokens = tokens_from_response(envelope)
        return {'text': text}
