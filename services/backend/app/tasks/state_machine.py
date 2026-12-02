"""Task state machine (BUILD_SPEC §2).

created → validated → queued → claimed → running → awaiting_approval → running
        → completed | failed | canceled | expired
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
    VALIDATED: frozenset({QUEUED, FAILED, CANCELED}),
    QUEUED: frozenset({CLAIMED, CANCELED, EXPIRED}),
    # claimed may return to queued during stale-lease recovery (fresh attempt).
    CLAIMED: frozenset({RUNNING, QUEUED, FAILED, CANCELED, EXPIRED}),
    RUNNING: frozenset({AWAITING_APPROVAL, COMPLETED, FAILED, CANCELED, EXPIRED}),
    AWAITING_APPROVAL: frozenset({RUNNING, COMPLETED, FAILED, CANCELED, EXPIRED}),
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


# Worker event type -> task state it drives (if any).
EVENT_STATE: dict[str, str] = {
    "task.started": RUNNING,
    "task.analyzing": RUNNING,
    "task.modifying": RUNNING,
    "task.awaiting_approval": AWAITING_APPROVAL,
    "task.completed": COMPLETED,
    "task.failed": FAILED,
    "task.canceled": CANCELED,
}
