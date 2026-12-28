"""Explicit local adapter registry. Network connectors use an operator-approved static model catalog."""
import hashlib
import time
from dataclasses import dataclass
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field
from .errors import ServiceError


class MockInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    text: str = Field(default='', max_length=10000)
    artifact_id: str | None = Field(default=None, max_length=80)


class MockParameters(BaseModel):
    model_config = ConfigDict(extra='forbid')
    delay_seconds: float = Field(default=0, ge=0, le=30)
    fail_first_attempts: int = Field(default=0, ge=0, le=3)


class DigestInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    source_artifact: str = Field(min_length=1, max_length=80)


class DigestParameters(BaseModel):
    model_config = ConfigDict(extra='forbid')


@dataclass
class ExecutionContext:
    task: dict
    service: object
    stop: object
    deadline: float
    model: dict | None = None
    identity: object = None
    metering_tokens: dict | None = None
    metering_pages: int | None = None
    attempt_kind: str = 'task'
    trace: object | None = None

    def check(self):
        if time.monotonic() >= self.deadline:
            raise ServiceError('RUNTIME_EXCEEDED', 'Model execution runtime limit reached')
        if self.service.cancelled(self.task):
            raise ServiceError('INTERRUPTED', 'Execution interrupted')

    def read_input(self):
        self.check()
        return self.service.read_task_input(self.task)


class LocalAdapter:
    supports_execution_guard = False
    # Only deterministic local work is replayable after lease loss in P1.
    replay_safe = True
    requires_upstream = False

    def validate(self, payload, parameters):
        inp = self.input_schema.model_validate(payload).model_dump()
        params = self.parameter_schema.model_validate(parameters).model_dump()
        return inp, params, inp.get(self.artifact_field)


class EchoAdapter(LocalAdapter):
    input_schema = MockInput
    parameter_schema = MockParameters
    artifact_field = 'artifact_id'

    def execute(self, ctx):
        task = ctx.task
        end = time.monotonic() + task['parameters']['delay_seconds']
        while time.monotonic() < end:
            ctx.check()
            ctx.stop.wait(min(.1, max(0, end-time.monotonic())))
        ctx.check()
        if task['attempts'] <= task['parameters']['fail_first_attempts']:
            raise ServiceError('MOCK_TRANSIENT', 'Injected recoverable failure', 503, True)
        artifact = None
        if task['input_artifact_id']:
            data, media = ctx.read_input()
            artifact = {'bytes': len(data), 'media_type': media}
        return {'text': task['input']['text'], 'input_artifact': artifact}


class DigestAdapter(LocalAdapter):
    input_schema = DigestInput
    parameter_schema = DigestParameters
    artifact_field = 'source_artifact'

    def execute(self, ctx):
        data, media = ctx.read_input()
        return {'sha256': hashlib.sha256(data).hexdigest(), 'bytes': len(data), 'media_type': media}


from .ocr_connector import OCRAdapter
from .document_ocr import DocumentOCRAdapter
from .ovis_ocr import OvisOCRAdapter
from .chat_connector import CHAT_DRIVER, ChatAdapter
from .responses_connector import RESPONSES_DRIVER, TEXT_MODEL, VISION_CHAT_MODELS, VISION_MODELS

_REGISTRY = {'mock': EchoAdapter(), 'local.sha256': DigestAdapter(), 'gpustack.ocr': OCRAdapter(),
             'gpustack.document_ocr': DocumentOCRAdapter(), 'gpustack.ovisocr3': OvisOCRAdapter(),
             CHAT_DRIVER: ChatAdapter(), RESPONSES_DRIVER: ChatAdapter()}


def supports_sync(driver):
    return driver in ('gpustack.ocr', CHAT_DRIVER, RESPONSES_DRIVER)


def supports_async(driver):
    return driver not in (CHAT_DRIVER, RESPONSES_DRIVER)


@dataclass(frozen=True)
class SyncProtocol:
    chat: Literal['text', 'vision', 'ocr'] | None
    responses: bool

    @property
    def streaming_chat(self) -> bool:
        return self.chat in ('text', 'vision')


def sync_protocol(name: str, driver: str) -> SyncProtocol:
    if driver == CHAT_DRIVER:
        return SyncProtocol('text', name == TEXT_MODEL)
    if driver == RESPONSES_DRIVER:
        return SyncProtocol('vision' if name in VISION_CHAT_MODELS else None, name in VISION_MODELS)
    return SyncProtocol('ocr' if driver == 'gpustack.ocr' else None, False)


# Old catalogs may specify a long asynchronous budget shared with sync OCR.
# Only opt in to the full sync budget on explicit migration of the model.
LEGACY_SYNC_CEILING_S = 120


def sync_runtime(model):
    runtime = model['max_runtime_s']
    return runtime if 'streaming' in model else min(runtime, LEGACY_SYNC_CEILING_S)


def adapter_for(driver):
    try:
        return _REGISTRY[driver]
    except KeyError:
        raise ValueError('Unverified adapter driver; real connectors require P2 verification') from None
