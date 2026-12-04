"""Task state machine (BUILD_SPEC §2, §10).

created → validated → queued → claimed → running → awaiting_approval → running
        → completed | failed | canceled | expired

Recovery edges (§10): claimed / running / awaiting_approval → queued.
Inline answers (§13): an ``assistant.query`` task is answered by the chat provider
at creation and goes validated → completed (``task.answered``) without ever being
queued. An approval decision (approved OR rejected) returns the task from
awaiting_approval to running; the worker finalizes it.
Only ``POST /v1/tasks/{id}/result`` finalizes a task; terminal worker *events*
(``task.completed`` / ``task.failed`` / ``task.canceled``) are stored but never
change state.
"""

from __future__ import annotations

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

TERMINAL = frozenset({COMPLETED, FAILED, CANCELED, EXPIRED})

# Allowed forward (and recovery) transitions.
TRANSITIONS: dict[str, frozenset[str]] = {
    CREATED: frozenset({VALIDATED, FAILED, CANCELED}),
    # validated → completed is the inline-answer path (assistant.query, §13).
    VALIDATED: frozenset({QUEUED, COMPLETED, FAILED, CANCELED}),
    QUEUED: frozenset({CLAIMED, CANCELED, EXPIRED}),
    # claimed/running/awaiting_approval may return to queued during stale-lease
    # recovery (fresh attempt). A worker may ask for approval straight from claimed.
    CLAIMED: frozenset({RUNNING, AWAITING_APPROVAL, QUEUED, FAILED, CANCELED, EXPIRED}),
    RUNNING: frozenset({AWAITING_APPROVAL, QUEUED, COMPLETED, FAILED, CANCELED, EXPIRED}),
    AWAITING_APPROVAL: frozenset({RUNNING, QUEUED, COMPLETED, FAILED, CANCELED, EXPIRED}),
    COMPLETED: frozenset(),
    FAILED: frozenset(),
    CANCELED: frozenset(),
    EXPIRED: frozenset(),
}


class IllegalTransition(Exception):
    def __init__(self, src: str, dst: str) -> None:
        super().__init__(f"Illegal task transition {src} -> {dst}")
        self.src = src
        self.dst = dst


def can_transition(src: str, dst: str) -> bool:
    return dst in TRANSITIONS.get(src, frozenset())


def assert_transition(src: str, dst: str) -> None:
    if not can_transition(src, dst):
        raise IllegalTransition(src, dst)


def is_terminal(state: str) -> bool:
    return state in TERMINAL


# Worker event type -> task state it drives (if any). Terminal states are
# deliberately absent: only submit_result finalizes (no false success).
EVENT_STATE: dict[str, str] = {
    "task.started": RUNNING,
    "task.analyzing": RUNNING,
    "task.modifying": RUNNING,
    "task.awaiting_approval": AWAITING_APPROVAL,
}

# Worker events that are informational only (stored, never change state).
INFORMATIONAL_TERMINAL_EVENTS = frozenset({"task.completed", "task.failed", "task.canceled"})

# Every event type the backend emits or accepts (contracts/events/event-envelope.schema.json).
EVENT_TYPES = frozenset({
    "task.created", "task.validated", "task.queued", "task.claimed",
    "task.started", "task.progress", "task.analyzing", "task.modifying",
    "task.test_run.completed", "task.awaiting_approval", "task.approval.decided",
    "task.diff.ready", "task.answered", "task.completed", "task.failed", "task.canceled",
    "task.expired",
})
