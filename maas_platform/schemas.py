from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field


DEFAULT_MAX_ATTEMPTS = 2
MAX_ATTEMPTS = 3
TASK_DETAIL_PATH = '/maas/v1/tasks/{ident}'


class TaskCreate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    model: str = Field(min_length=1, max_length=128)
    input: dict[str, Any]
    parameters: dict[str, Any] = Field(default_factory=dict)
    timeout_seconds: int = Field(default=120, ge=1, le=3600)
    max_attempts: int = Field(default=DEFAULT_MAX_ATTEMPTS, ge=1, le=MAX_ATTEMPTS)


def default_task_timeout(driver: str) -> int:
    return 900 if driver == 'gpustack.document_ocr' else TaskCreate.model_fields['timeout_seconds'].default


# Public task envelope is independent from each model's payload schema.
from datetime import datetime
from typing import Literal


TaskStatus = Literal['QUEUED','RUNNING','RETRY_WAIT','CANCEL_REQUESTED','CANCELLED','SUCCEEDED','FAILED']


class ListedModel(BaseModel):
    id: str
    object: Literal['model']
    created: int
    owned_by: str


class ModelList(BaseModel):
    object: Literal['list']
    data: list[ListedModel]


class TaskFields(BaseModel):
    id: str
    model: str
    revision: str
    attempts: int = Field(ge=0)
    result_artifact_id: str | None
    deadline: datetime
    created_at: datetime
    updated_at: datetime


class TaskView(TaskFields):
    state: TaskStatus
    error_code: str | None


class TaskError(BaseModel):
    code: str
    message: str


class TaskResponse(TaskFields):
    status: TaskStatus
    error: TaskError | None


class TaskArtifactSummary(BaseModel):
    id: str | None
    expires_at: datetime | None
    deleted_at: datetime | None
    status: Literal['AVAILABLE', 'EXPIRED', 'DELETED', 'METADATA_UNAVAILABLE']


class TaskDetail(TaskResponse):
    execution_state: Literal['DISPATCHING','UNKNOWN','COMPLETED','RESOLVED'] | None = None
    result: dict[str, Any] | None
    usage: dict[str, Any] | None
    input_artifact: TaskArtifactSummary | None
    result_artifact: TaskArtifactSummary | None


class ApiErrorDetail(BaseModel):
    code: str
    message: str
    retryable: bool
    request_id: str
    timeout_phase: Literal['connect', 'first_output', 'idle', 'total'] | None = None


class ApiError(BaseModel):
    error: ApiErrorDetail
