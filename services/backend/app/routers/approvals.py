"""Approvals: decision endpoint with stale-hash (APR-01) and replay (APR-02)
protection, and deny-on-expiry."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends
from sqlmodel import Session

from ..audit import record_audit
from ..db import Approval, Task, get_session
from ..errors import forbidden, not_found
from ..ids import iso
from ..policy import decide_approval, list_approvals_for_owner
from ..schemas import ApprovalDecision, ApprovalOut
from ..security import DeviceContext, require_device
from ..tasks import service
from ..tasks import state_machine as sm

router = APIRouter(tags=["approvals"])


def approval_out(a: Approval) -> ApprovalOut:
    return ApprovalOut(
        id=a.id, task_id=a.task_id, action_summary=a.action_summary,
        action_hash=a.action_hash, risk_level=a.risk_level,
        expires_at=a.expires_at, nonce=a.nonce,
        decision=a.decision, decided_at=a.decided_at, decided_by=a.decided_by,
    )


@router.get("/v1/approvals", response_model=list[ApprovalOut])
def list_approvals(
    status: Literal["pending", "decided", "all"] = "pending",
    ctx: DeviceContext = Depends(require_device),
    session: Session = Depends(get_session),
) -> list[ApprovalOut]:
    """The caller's approvals across tasks. Default: pending AND unexpired."""
    return [approval_out(a) for a in list_approvals_for_owner(session, ctx.user.id, status)]


@router.post("/v1/approvals/{id}/decision", response_model=ApprovalOut)
def decide(
    id: str,
    body: ApprovalDecision,
    ctx: DeviceContext = Depends(require_device),
    session: Session = Depends(get_session),
) -> ApprovalOut:
    approval = session.get(Approval, id)
    if approval is None:
        raise not_found("Approval not found")
    task = session.get(Task, approval.task_id)
    if task is None or task.owner_id != ctx.user.id:
        # Owner-scoped: never decide another user's approval.
        raise forbidden("You do not own this approval")

    decide_approval(
        approval, decision=body.decision, presented_nonce=body.nonce, decided_by=ctx.device.id
    )
    session.add(approval)

    # Reflect the decision into the task's lifecycle (BUILD_SPEC §13): approved OR
    # rejected returns the task to ``running`` — the worker reads ``last_approval``
    # and either pushes or skips the push. A rejection is not a failure: the commit
    # on the branch is still valid work. ``resumed_at`` restarts the runtime
    # backstop so the approval wait never counts as runtime.
    if task.state == sm.AWAITING_APPROVAL:
        task.resumed_at = iso()
        service.set_state(session, task, sm.RUNNING,
                          event_type="task.approval.decided", payload={"decision": body.decision})
    else:
        service.emit_event(session, task.id, "task.approval.decided", {"decision": body.decision})

    record_audit(
        session, action="approval.decide",
        outcome="allow" if body.decision == "approved" else "deny",
        actor_id=ctx.device.id, resource_id=approval.id, detail={"decision": body.decision},
    )
    session.commit()
    return approval_out(approval)
