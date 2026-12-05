"""Capability -> risk policy, capability grants, and scoped approvals.

Mapping (BUILD_SPEC §2):
  read_repo                 -> read_only
  edit_branch / format_code -> workspace_edit
  run_tests / run_build     -> local_test
  network_access            -> network_access
  git_commit                -> git_write
  git_push                  -> git_write  (requires FRESH approval)
  (deleting outside worktree -> destructive)

Principle (BUILD_SPEC §0/§7): an LLM can request an action but cannot authorize
its own action. ``git_push`` and anything destructive always require a separate,
fresh, single-use, time-limited approval — never implied by task submission.
"""

from __future__ import annotations

from sqlmodel import Session, select

from ..db import Approval, Task
from ..errors import conflict
from ..ids import action_hash as hash_action
from ..ids import is_past, iso, iso_in, new_id, nonce

CAPABILITY_RISK: dict[str, str] = {
    "read_repo": "read_only",
    "edit_branch": "workspace_edit",
    "format_code": "workspace_edit",
    "run_tests": "local_test",
    "run_build": "local_test",
    "network_access": "network_access",
    "git_commit": "git_write",
    "git_push": "git_write",
}

# Ascending severity used to pick the dominant risk of a task.
RISK_ORDER = [
    "read_only",
    "workspace_edit",
    "local_test",
    "network_access",
    "git_write",
    "external_send",
    "destructive",
]

# Capabilities that ALWAYS need a fresh, scoped approval before the worker may
# execute them, regardless of task-level requires_review.
APPROVAL_REQUIRED: set[str] = {"git_push"}


def risk_for_capability(cap: str) -> str:
    return CAPABILITY_RISK.get(cap, "destructive")


def risk_for_capabilities(caps: list[str]) -> str:
    dominant = "read_only"
    for cap in caps:
        r = risk_for_capability(cap)
        if RISK_ORDER.index(r) > RISK_ORDER.index(dominant):
            dominant = r
    return dominant


def requires_fresh_approval(caps: list[str]) -> list[str]:
    """Subset of requested capabilities that need a fresh scoped approval."""
    return [c for c in caps if c in APPROVAL_REQUIRED]


def grant_capabilities(requested: list[str]) -> list[str]:
    """Policy grant decision.

    All recognized requested capabilities are granted to the worker's execution
    scope, but capabilities in APPROVAL_REQUIRED remain GATED: the worker is told
    it may use them only once a matching fresh approval is decided. Unknown
    capabilities are dropped (never silently escalated).
    """
    return [c for c in requested if c in CAPABILITY_RISK]


def canonical_action(task_id: str, action_summary: str) -> str:
    """Canonical string that the action_hash binds to (what the UI displays)."""
    return f"{task_id}|{action_summary}"


def create_approval(
    session: Session,
    *,
    task_id: str,
    action_summary: str,
    risk_level: str,
    ttl_seconds: int,
) -> Approval:
    """Create a scoped, single-use, time-limited approval.

    Carries a stable id, an action_hash bound to the exact displayed action, a
    risk_level, an expiry, and a nonce. Safe default = deny on expiry.
    """
    approval = Approval(
        id=new_id(),
        task_id=task_id,
        action_summary=action_summary,
        action_hash=hash_action(canonical_action(task_id, action_summary)),
        risk_level=risk_level,
        expires_at=iso_in(ttl_seconds),
        nonce=nonce(),
        decision=None,
        decided_at=None,
        decided_by=None,
        created_at=iso(),
    )
    session.add(approval)
    return approval


def decide_approval(
    approval: Approval,
    *,
    decision: str,
    presented_nonce: str,
    decided_by: str | None,
) -> Approval:
    """Record an approval decision with full gating.

    Raises 409 for:
      * APR-01 — stale hash: the stored action_hash no longer matches a fresh
        hash of the action that will execute (the displayed command changed).
      * APR-02 — replayed/invalid nonce: the nonce does not match, or a decision
        was already recorded (single-use).
      * expiry — deny on expiry (safe default).
    """
    # Already decided => nonce is consumed (APR-02 replay).
    if approval.decision is not None or approval.decided_at is not None:
        raise conflict("Approval already decided (nonce consumed)")

    # Nonce must match exactly (APR-02 invalid/replayed nonce).
    if presented_nonce != approval.nonce:
        raise conflict("Approval nonce mismatch or replayed")

    # Deny on expiry (safe default).
    if is_past(approval.expires_at):
        raise conflict("Approval expired (deny on expiry)")

    # APR-01 — the bound action must still match what was shown/hashed.
    expected = hash_action(canonical_action(approval.task_id, approval.action_summary))
    if expected != approval.action_hash:
        raise conflict("Approval action hash is stale")

    approval.decision = decision
    approval.decided_at = iso()
    approval.decided_by = decided_by
    return approval


def is_pending(approval: Approval) -> bool:
    """Undecided AND unexpired (an expired approval is denied by default)."""
    return approval.decision is None and not is_past(approval.expires_at)


def pending_approval_for_task(session: Session, task_id: str) -> Approval | None:
    rows = session.exec(
        select(Approval).where(Approval.task_id == task_id, Approval.decision.is_(None))
    ).all()
    pending = [a for a in rows if is_pending(a)]
    return pending[-1] if pending else None


def last_approval_for_task(session: Session, task_id: str) -> Approval | None:
    """The most recently created approval of the task, decided or not (§13).

    The worker polls this to learn the decision (``pending_approval`` hides a
    decided one). Rows from before Phase 5 have no ``created_at``; they sort last.
    """
    rows = session.exec(
        select(Approval)
        .where(Approval.task_id == task_id)
        .order_by(Approval.created_at.desc(), Approval.expires_at.desc())
    ).all()
    return rows[0] if rows else None


def list_approvals_for_owner(session: Session, owner_id: str, status: str) -> list[Approval]:
    """Owner-scoped approvals across tasks.

    ``pending`` = undecided and unexpired; ``decided`` = a decision recorded;
    ``all`` = every approval on the owner's tasks.
    """
    rows = session.exec(
        select(Approval)
        .join(Task, Task.id == Approval.task_id)
        .where(Task.owner_id == owner_id)
        .order_by(Approval.expires_at)
    ).all()
    if status == "pending":
        return [a for a in rows if is_pending(a)]
    if status == "decided":
        return [a for a in rows if a.decision is not None]
    return list(rows)
