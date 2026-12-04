"""Pydantic v2 request/response models matching contracts/openapi.yaml."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

TaskState = Literal[
    "created", "validated", "queued", "claimed", "running",
    "awaiting_approval", "completed", "failed", "canceled", "expired",
]
Capability = Literal[
    "read_repo", "edit_branch", "run_tests", "run_build",
    "format_code", "git_commit", "git_push", "network_access",
]
RiskClass = Literal[
    "read_only", "workspace_edit", "local_test", "network_access",
    "git_write", "external_send", "destructive",
]


# ---- health / auth -------------------------------------------------------

class Health(BaseModel):
    status: Literal["ok"] = "ok"
    version: str
    time: str


class UserOut(BaseModel):
    id: str
    created_at: str


class DeviceOut(BaseModel):
    id: str
    type: str | None = None
    name: str | None = None
    last_seen_at: str | None = None
    revoked_at: str | None = None


class Me(BaseModel):
    user: UserOut
    device: DeviceOut | None = None


class PairStartOut(BaseModel):
    pairing_code: str
    expires_at: str


class DevicePairFinish(BaseModel):
    pairing_code: str
    device_type: Literal["iphone", "watch"]
    public_key: str
    device_name: str


class TokenPair(BaseModel):
    device_id: str
    access_token: str
    refresh_token: str
    expires_in: int | None = None


class RefreshIn(BaseModel):
    refresh_token: str


# ---- workers -------------------------------------------------------------

class WorkerOut(BaseModel):
    id: str
    name: str | None = None
    platform: str | None = None
    capabilities: list[str] = Field(default_factory=list)
    last_heartbeat: str | None = None
    online: bool = False
    revoked_at: str | None = None


class WorkerPairStartOut(BaseModel):
    pairing_challenge: str
    expires_at: str


class WorkerPairFinish(BaseModel):
    pairing_challenge: str
    name: str
    platform: str
    capabilities: list[str]


class WorkerPairFinishOut(BaseModel):
    worker_id: str
    worker_token: str


class HeartbeatOut(BaseModel):
    ok: bool = True


# ---- projects ------------------------------------------------------------

class ProjectOut(BaseModel):
    id: str
    display_name: str
    worker_id: str
    path_key: str


class ProjectCreate(BaseModel):
    display_name: str
    worker_id: str
    path_key: str


# ---- tasks ---------------------------------------------------------------

class TaskCreate(BaseModel):
    client_request_id: str
    project_id: str | None = None
    worker_id: str | None = None
    task_type: Literal["coding.request", "assistant.query"]
    instruction: str = ""
    requested_capabilities: list[Capability] = Field(default_factory=list)
    max_runtime_seconds: int = 1800
    requires_review: bool = True


class TaskOut(BaseModel):
    id: str
    task_type: str
    state: TaskState
    project_id: str | None = None
    worker_id: str | None = None
    instruction: str = ""
    requested_capabilities: list[str] = Field(default_factory=list)
    # Echoed so clients can retry a task faithfully (BUILD_SPEC §11).
    max_runtime_seconds: int = 1800
    requires_review: bool = True
    created_at: str
    updated_at: str


class TestResult(BaseModel):
    command_id: str
    passed: int | None = None
    failed: int | None = None
    exit_code: int


class CodingResult(BaseModel):
    task_id: str
    status: Literal["completed", "failed", "canceled"]
    project_id: str | None = None
    branch: str | None = None
    summary: str | None = None
    files_changed: list[str] = Field(default_factory=list)
    test_results: list[TestResult] = Field(default_factory=list)
    review_required: bool | None = None
    artifacts: list[str] = Field(default_factory=list)
    commit_created: bool = False
    pushed: bool = False
    error: str | None = None


class ApprovalOut(BaseModel):
    id: str
    task_id: str
    action_summary: str
    action_hash: str
    risk_level: RiskClass
    expires_at: str
    nonce: str
    decision: str | None = None
    decided_at: str | None = None
    decided_by: str | None = None


ArtifactKind = Literal["diff", "log"]


class ArtifactMeta(BaseModel):
    """Metadata for an uploaded artifact; the bytes come from the download route."""

    id: str
    task_id: str
    kind: str
    name: str
    size: int
    content_hash: str | None = None
    created_at: str


class TaskDetail(TaskOut):
    latest_sequence: int = 0
    granted_capabilities: list[str] = Field(default_factory=list)
    result: CodingResult | None = None
    pending_approval: ApprovalOut | None = None
    # The most recently created approval, decided or not (the worker polls it; §13).
    last_approval: ApprovalOut | None = None
    branch: str | None = None
    artifacts: list[ArtifactMeta] = Field(default_factory=list)


class ClaimedTask(TaskOut):
    lease_expiry: str
    attempt: int
    granted_capabilities: list[str] = Field(default_factory=list)
    path_key: str | None = None
    # The user's runtime cap; the worker must enforce it (the server backstops).
    max_runtime_seconds: int = 1800
    requires_review: bool = True


class EventOut(BaseModel):
    event_id: str
    task_id: str
    sequence: int
    type: str
    occurred_at: str
    payload: dict = Field(default_factory=dict)
    visibility: Literal["owner"] = "owner"


class EventCreate(BaseModel):
    type: str
    payload: dict = Field(default_factory=dict)


class ApprovalDecision(BaseModel):
    decision: Literal["approved", "rejected"]
    nonce: str


# ---- conversations / audio ----------------------------------------------

class ConversationOut(BaseModel):
    id: str
    created_at: str
    last_message_at: str | None = None


class MessageCreate(BaseModel):
    content: str


class MessageOut(BaseModel):
    id: str
    conversation_id: str
    role: str
    content: str
    created_at: str
    provider: str | None = None


class TranscriptionOut(BaseModel):
    transcript: str
    locale: str | None = None
    confidence: float | None = None


class SpeechIn(BaseModel):
    text: str
    voice: str | None = None


# ---- assistant turns (BUILD_SPEC §13) --------------------------------------

class AssistantTurnRequest(BaseModel):
    client_request_id: str
    text: str = Field(min_length=1)
    conversation_id: str | None = None
    locale: str | None = None
    source: Literal["watch", "phone"]


class ProposedTask(BaseModel):
    """What the client may turn into ``POST /v1/tasks`` after the human confirms."""

    task_type: Literal["coding.request"] = "coding.request"
    project_id: str
    project_name: str
    instruction: str
    requested_capabilities: list[Capability] = Field(default_factory=list)
    max_runtime_seconds: int = 1800
    requires_review: bool = True
    reason: str


class AssistantTurn(BaseModel):
    """Exactly one of ``answer_text`` / ``proposed_task`` is non-null."""

    turn_id: str
    conversation_id: str
    answer_text: str | None = None
    proposed_task: ProposedTask | None = None
    provider: str
    model: str


# ---- integrations --------------------------------------------------------

class IntegrationConnectOut(BaseModel):
    authorize_url: str | None = None
    state: str | None = None
