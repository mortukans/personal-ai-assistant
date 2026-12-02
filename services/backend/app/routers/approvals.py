"""Approvals: decision endpoint with stale-hash (APR-01) and replay (APR-02)
protection, and deny-on-expiry."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlmodel import Session

from ..audit import record_audit
from ..db import Approval, Task, get_session
from ..errors import forbidden, not_found
from ..policy import decide_approval
from ..schemas import ApprovalDecision, ApprovalOut
from ..security import DeviceContext, require_device
from ..tasks import service
from ..tasks import state_machine as sm

router = APIRouter(tags=["approvals"])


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

    # Reflect the decision into the task's lifecycle.
    if task.state == sm.AWAITING_APPROVAL:
        if body.decision == "approved":
            service.set_state(session, task, sm.RUNNING,
                              event_type="task.approval.decided", payload={"decision": "approved"})
        else:
            service.set_state(session, task, sm.FAILED,
                              event_type="task.approval.decided", payload={"decision": "rejected"})
    else:
        service.emit_event(session, task.id, "task.approval.decided", {"decision": body.decision})

    record_audit(
        session, action="approval.decide",
        outcome="allow" if body.decision == "approved" else "deny",
        actor_id=ctx.device.id, resource_id=approval.id, detail={"decision": body.decision},
    )
    session.commit()
    return ApprovalOut(
        id=approval.id, task_id=approval.task_id, action_summary=approval.action_summary,
        action_hash=approval.action_hash, risk_level=approval.risk_level,
        expires_at=approval.expires_at, nonce=approval.nonce,
        decision=approval.decision, decided_at=approval.decided_at,
    )
