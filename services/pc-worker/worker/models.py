"""Typed models shared across the worker.

Wire-facing shapes (events, CodingResult, ClaimedTask) match ``contracts/`` exactly.
Runtime-only shapes that carry live objects (CodingJob, ProjectPolicy) are
dataclasses so they can hold the worker-owned execution context.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:  # avoid a runtime import cycle with execution.*
    from worker.execution.workspace import Workspace


# ---------------------------------------------------------------------------
# Canonical enums (BUILD_SPEC §2) — exact string values.
# ---------------------------------------------------------------------------


class TaskState(StrEnum):
    CREATED = "created"
    VALIDATED = "validated"
    QUEUED = "queued"
    CLAIMED = "claimed"
    RUNNING = "running"
    AWAITING_APPROVAL = "awaiting_approval"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELED = "canceled"
    EXPIRED = "expired"


class Capability(StrEnum):
    READ_REPO = "read_repo"
    EDIT_BRANCH = "edit_branch"
    RUN_TESTS = "run_tests"
    RUN_BUILD = "run_build"
    FORMAT_CODE = "format_code"
    GIT_COMMIT = "git_commit"
    GIT_PUSH = "git_push"
    NETWORK_ACCESS = "network_access"


class RiskClass(StrEnum):
    READ_ONLY = "read_only"
    WORKSPACE_EDIT = "workspace_edit"
    LOCAL_TEST = "local_test"
    NETWORK_ACCESS = "network_access"
    GIT_WRITE = "git_write"
    EXTERNAL_SEND = "external_send"
    DESTRUCTIVE = "destructive"


class EventType(StrEnum):
    """Dot-namespaced event ``type`` strings (event-envelope.schema.json)."""

    CREATED = "task.created"
    VALIDATED = "task.validated"
    QUEUED = "task.queued"
    CLAIMED = "task.claimed"
    STARTED = "task.started"
    PROGRESS = "task.progress"
    ANALYZING = "task.analyzing"
    MODIFYING = "task.modifying"
    TEST_RUN_COMPLETED = "task.test_run.completed"
    AWAITING_APPROVAL = "task.awaiting_approval"
    APPROVAL_DECIDED = "task.approval.decided"
    DIFF_READY = "task.diff.ready"
    COMPLETED = "task.completed"
    FAILED = "task.failed"
    CANCELED = "task.canceled"


class ResultStatus(StrEnum):
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELED = "canceled"


# ---------------------------------------------------------------------------
# Wire models.
# ---------------------------------------------------------------------------


class Approval(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    task_id: str
    action_summary: str | None = None
    action_hash: str | None = None
    risk_level: str | None = None
    expires_at: str | None = None
    nonce: str | None = None
    decision: str | None = None  # "approved" | "rejected" | None
    decided_at: str | None = None
    decided_by: str | None = None


class ClaimedTask(BaseModel):
    """Payload returned by ``GET /v1/workers/next-task`` (ClaimedTask schema)."""

    model_config = ConfigDict(extra="ignore")

    id: str
    task_type: str
    state: str
    project_id: str | None = None
    worker_id: str | None = None
    instruction: str = ""
    requested_capabilities: list[str] = Field(default_factory=list)
    created_at: str | None = None
    updated_at: str | None = None
    lease_expiry: str | None = None
    attempt: int = 1
    granted_capabilities: list[str] = Field(default_factory=list)
    path_key: str | None = None
    # The user's runtime cap; the worker enforces it. Defaults mirror TaskCreate.
    max_runtime_seconds: int = Field(default=1800, ge=1)
    # Whether the result must be reviewed by a human; reported back as review_required.
    requires_review: bool = True


class TaskDetail(BaseModel):
    """Subset of TaskDetail the worker polls for cancellation / approval state."""

    model_config = ConfigDict(extra="ignore")

    id: str
    state: str
    latest_sequence: int = 0
    branch: str | None = None
    pending_approval: Approval | None = None
    # The most recently created approval, decided or not (BUILD_SPEC §13): the
    # approval loop polls this for the decision on its own ``git push``.
    last_approval: Approval | None = None


class TestResult(BaseModel):
    command_id: str
    passed: int = 0
    failed: int = 0
    exit_code: int


class CodingResult(BaseModel):
    """Machine-verified result (coding-result.schema.json).

    ``additionalProperties: false`` in the contract, so this model forbids extras.
    """

    model_config = ConfigDict(extra="forbid")

    task_id: str
    status: ResultStatus
    project_id: str | None = None
    branch: str | None = None
    summary: str | None = None
    files_changed: list[str] = Field(default_factory=list)
    test_results: list[TestResult] = Field(default_factory=list)
    review_required: bool = True
    artifacts: list[str] = Field(default_factory=list)
    commit_created: bool = False
    pushed: bool = False
    error: str | None = None


# ---------------------------------------------------------------------------
# Runtime models.
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class WorkerEvent:
    """A worker-emitted event (POST /v1/tasks/{id}/events body = {type, payload})."""

    type: EventType
    payload: dict = field(default_factory=dict)


@dataclass(slots=True)
class ProjectPolicy:
    """Effective, worker-side policy for one task.

    Capabilities are what the backend *granted* for this task (not what was
    merely requested). ``push_authorized`` is true only when ``git_push`` was
    granted AND a fresh, undecided-to-approved approval is present (BUILD_SPEC §7).
    """

    project_id: str
    path: str
    granted_capabilities: frozenset[Capability]
    workspace_roots: tuple[str, ...]
    allowed_commands: dict[str, list[str]] = field(default_factory=dict)
    secret_globs: tuple[str, ...] = ()
    requires_review: bool = True
    max_runtime_seconds: int = 1800
    push_authorized: bool = False

    def allows(self, cap: Capability) -> bool:
        return cap in self.granted_capabilities


@dataclass(slots=True)
class CodingJob:
    """Everything an adapter needs to run one job.

    The adapter edits files inside ``workspace.worktree_path`` and may request
    worker-owned command runs via ``workspace.run_command``. It MUST NOT shell out
    on its own or touch anything outside the worktree.
    """

    task_id: str
    project_id: str
    instruction: str
    mode: str  # mock adapter: success | failure | timeout ; real adapter: "real"
    branch: str
    max_runtime_seconds: int
    workspace: Workspace
