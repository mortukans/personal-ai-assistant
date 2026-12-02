"""Task service: idempotent creation, monotonic events, leases, recovery.

Invariants enforced here:
  * ``client_request_id`` is an idempotency key: the same id twice yields the
    SAME logical task and exactly one queue entry (JOB-01).
  * Events carry a monotonic per-task ``sequence`` starting at 1; clients
    reconnect with ``?after=<seq>`` and lose/duplicate nothing (JOB-04).
  * A claim creates a lease. On lease expiry the backend FIRST establishes that
    the old worker process is not still alive, and NEVER blindly re-runs a
    destructive action (JOB-02).
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, func, select

from ..audit import record_audit
from ..blobs import get_blob_store
from ..config import Settings
from ..db import Approval, Artifact, Project, Task, TaskEvent, TaskLease, User, Worker
from ..errors import not_found
from ..ids import iso, iso_in, new_id, parse_iso
from ..ids import now as utcnow
from ..policy import grant_capabilities, risk_for_capabilities
from . import state_machine as sm

# ---------------------------------------------------------------------------
# Events
# ---------------------------------------------------------------------------

def _next_seq(session: Session, task_id: str) -> int:
    current = session.exec(
        select(func.max(TaskEvent.seq)).where(TaskEvent.task_id == task_id)
    ).one()
    return (current or 0) + 1


def emit_event(
    session: Session, task_id: str, type_: str, payload: dict | None = None
) -> TaskEvent:
    """Append an event with the next monotonic sequence for this task."""
    payload = payload or {}
    for _ in range(5):  # retry on the unique (task_id, seq) constraint under races
        seq = _next_seq(session, task_id)
        ev = TaskEvent(
            id=new_id(),
            task_id=task_id,
            seq=seq,
            kind=type_,
            payload_ref=json.dumps(payload),
            created_at=iso(),
        )
        session.add(ev)
        try:
            session.flush()
            return ev
        except IntegrityError:
            session.rollback()
            continue
    raise RuntimeError("Could not allocate a unique event sequence")


def event_to_dict(ev: TaskEvent) -> dict:
    return {
        "event_id": ev.id,
        "task_id": ev.task_id,
        "sequence": ev.seq,
        "type": ev.kind,
        "occurred_at": ev.created_at,
        "payload": json.loads(ev.payload_ref) if ev.payload_ref else {},
        "visibility": "owner",
    }


def get_events(session: Session, task_id: str, after: int = 0) -> list[dict]:
    rows = session.exec(
        select(TaskEvent)
        .where(TaskEvent.task_id == task_id, TaskEvent.seq > after)
        .order_by(TaskEvent.seq)
    ).all()
    return [event_to_dict(r) for r in rows]


def latest_sequence(session: Session, task_id: str) -> int:
    return session.exec(
        select(func.max(TaskEvent.seq)).where(TaskEvent.task_id == task_id)
    ).one() or 0


# ---------------------------------------------------------------------------
# State transitions
# ---------------------------------------------------------------------------

def set_state(
    session: Session,
    task: Task,
    new_state: str,
    *,
    event_type: str | None = None,
    payload: dict | None = None,
) -> None:
    sm.assert_transition(task.state, new_state)
    task.state = new_state
    task.updated_at = iso()
    session.add(task)
    if event_type:
        emit_event(session, task.id, event_type, payload)


# ---------------------------------------------------------------------------
# Creation (idempotent)
# ---------------------------------------------------------------------------

@dataclass
class CreateResult:
    task: Task
    created: bool


def _caps_list(raw: str | None) -> list[str]:
    return json.loads(raw) if raw else []


def create_task(session: Session, owner: User, body) -> CreateResult:
    """Create a task idempotently keyed on (owner_id, client_request_id)."""
    existing = session.exec(
        select(Task).where(
            Task.owner_id == owner.id,
            Task.idempotency_key == body.client_request_id,
        )
    ).first()
    if existing is not None:
        return CreateResult(task=existing, created=False)

    requested = list(body.requested_capabilities)
    granted = grant_capabilities(requested)
    task = Task(
        id=new_id(),
        owner_id=owner.id,
        project_id=body.project_id,
        worker_id=body.worker_id,
        type=body.task_type,
        instruction=body.instruction or "",
        requested_capabilities=json.dumps(requested),
        granted_capabilities=json.dumps(granted),
        state=sm.CREATED,
        idempotency_key=body.client_request_id,
        max_runtime_seconds=body.max_runtime_seconds,
        requires_review=1 if body.requires_review else 0,
        created_at=iso(),
        updated_at=iso(),
    )
    session.add(task)
    try:
        session.flush()
    except IntegrityError:
        # Concurrent create with the same idempotency key: return the winner.
        session.rollback()
        again = session.exec(
            select(Task).where(
                Task.owner_id == owner.id,
                Task.idempotency_key == body.client_request_id,
            )
        ).first()
        if again is not None:
            return CreateResult(task=again, created=False)
        raise

    emit_event(session, task.id, "task.created", {})
    set_state(session, task, sm.VALIDATED, event_type="task.validated", payload={})
    set_state(
        session,
        task,
        sm.QUEUED,
        event_type="task.queued",
        payload={"granted_capabilities": granted},
    )
    record_audit(
        session,
        action="task.create",
        outcome="ok",
        actor_id=owner.id,
        resource_id=task.id,
        detail={"task_type": task.type, "requested_capabilities": requested},
    )
    return CreateResult(task=task, created=True)


def list_tasks(session: Session, owner: User, status: str | None) -> list[Task]:
    stmt = select(Task).where(Task.owner_id == owner.id)
    if status:
        stmt = stmt.where(Task.state == status)
    return list(session.exec(stmt.order_by(Task.created_at)).all())


def get_owned_task(session: Session, task_id: str, owner: User) -> Task:
    """Fetch a task enforcing owner scope: cross-user -> 403, missing -> 404."""
    task = session.get(Task, task_id)
    if task is None:
        raise not_found("Task not found")
    if task.owner_id != owner.id:
        from ..errors import forbidden

        raise forbidden("You do not own this task")
    return task


# ---------------------------------------------------------------------------
# Claim + lease
# ---------------------------------------------------------------------------

@dataclass
class ClaimOutcome:
    task: Task
    lease: TaskLease
    granted: list[str]
    path_key: str | None


def claim_next_task(session: Session, worker: Worker, settings: Settings) -> ClaimOutcome | None:
    """Claim the oldest queued task for this worker's user, creating a lease."""
    stmt = (
        select(Task)
        .where(
            Task.owner_id == worker.user_id,
            Task.state == sm.QUEUED,
            ((Task.worker_id == worker.id) | (Task.worker_id.is_(None))),
        )
        .order_by(Task.created_at)
    )
    for task in session.exec(stmt).all():
        # A fresh queued task should not already hold a lease; recovery re-queues
        # only after clearing the old lease. Guard anyway.
        existing_lease = session.get(TaskLease, task.id)
        attempt = (existing_lease.attempt if existing_lease else 0) + 1
        task.worker_id = worker.id
        set_state(
            session, task, sm.CLAIMED,
            event_type="task.claimed", payload={"worker_id": worker.id},
        )
        if existing_lease is not None:
            existing_lease.worker_id = worker.id
            existing_lease.lease_expiry = iso_in(settings.lease_seconds)
            existing_lease.attempt = attempt
            existing_lease.heartbeat_at = iso()
            lease = existing_lease
        else:
            lease = TaskLease(
                task_id=task.id,
                worker_id=worker.id,
                lease_expiry=iso_in(settings.lease_seconds),
                attempt=attempt,
                heartbeat_at=iso(),
            )
        session.add(lease)
        path_key = None
        if task.project_id:
            project = session.get(Project, task.project_id)
            path_key = project.path_key if project else None
        record_audit(
            session,
            action="task.claim",
            outcome="ok",
            actor_id=worker.id,
            resource_id=task.id,
            detail={"attempt": attempt},
        )
        return ClaimOutcome(
            task=task,
            lease=lease,
            granted=_caps_list(task.granted_capabilities),
            path_key=path_key,
        )
    return None


def heartbeat(session: Session, worker: Worker, settings: Settings) -> None:
    worker.last_heartbeat = iso()
    session.add(worker)
    # Extend leases this worker currently holds.
    leases = session.exec(
        select(TaskLease).where(TaskLease.worker_id == worker.id)
    ).all()
    for lease in leases:
        lease.lease_expiry = iso_in(settings.lease_seconds)
        lease.heartbeat_at = iso()
        session.add(lease)


# ---------------------------------------------------------------------------
# Worker events + result
# ---------------------------------------------------------------------------

def append_worker_event(
    session: Session, task: Task, type_: str, payload: dict, settings: Settings
) -> TaskEvent:
    """Append a worker-produced event and drive state where the type implies it.

    An ``task.awaiting_approval`` event whose payload names a capability in the
    approval-required set creates a fresh, scoped Approval (never implied by the
    original task submission).
    """
    from ..policy import create_approval  # local import avoids a cycle

    target = sm.EVENT_STATE.get(type_)
    if target and task.state != target and sm.can_transition(task.state, target):
        set_state(session, task, target)

    ev = emit_event(session, task.id, type_, payload)

    if type_ == "task.awaiting_approval":
        risk = payload.get("risk_level") or risk_for_capabilities(
            [payload.get("capability", "")] if payload.get("capability") else []
        )
        summary = payload.get("action_summary", f"High-risk action on task {task.id}")
        create_approval(
            session,
            task_id=task.id,
            action_summary=summary,
            risk_level=risk if risk != "read_only" else "git_write",
            ttl_seconds=settings.approval_ttl,
        )
    return ev


def _store_result(session: Session, task: Task, result: dict) -> None:
    store = get_blob_store()
    key, digest = store.put(json.dumps(result).encode("utf-8"), kind="result")
    session.add(
        Artifact(
            id=new_id(),
            task_id=task.id,
            kind="result",
            storage_key=key,
            content_hash=digest,
            created_at=iso(),
        )
    )


def latest_result(session: Session, task_id: str) -> dict | None:
    rows = session.exec(
        select(Artifact)
        .where(Artifact.task_id == task_id, Artifact.kind == "result")
        .order_by(Artifact.created_at)
    ).all()
    if not rows:
        return None
    return json.loads(get_blob_store().get(rows[-1].storage_key).decode("utf-8"))


def submit_result(session: Session, task: Task, result: dict, settings: Settings) -> None:
    """Record a worker-submitted, machine-verified result and finalize state."""
    status = result.get("status", "completed")
    _store_result(session, task, result)
    if result.get("branch"):
        pass  # branch is reconstructed from the stored result in task detail
    target = {
        "completed": sm.COMPLETED,
        "failed": sm.FAILED,
        "canceled": sm.CANCELED,
    }.get(status, sm.COMPLETED)

    if sm.is_terminal(task.state):
        # Idempotent: a duplicate result submission does not re-finalize.
        return
    if task.state in (sm.CLAIMED, sm.AWAITING_APPROVAL):
        # Worker may submit directly from claimed/awaiting without a running ping.
        if sm.can_transition(task.state, sm.RUNNING):
            set_state(session, task, sm.RUNNING, event_type="task.started", payload={})
    event_type = {
        sm.COMPLETED: "task.completed",
        sm.FAILED: "task.failed",
        sm.CANCELED: "task.canceled",
    }[target]
    set_state(
        session,
        task,
        target,
        event_type=event_type,
        payload={"review_required": result.get("review_required", False)},
    )
    # Release the lease on a terminal result.
    lease = session.get(TaskLease, task.id)
    if lease is not None:
        session.delete(lease)
    record_audit(
        session,
        action="task.result",
        outcome="ok" if status == "completed" else status,
        actor_id=task.worker_id,
        resource_id=task.id,
        detail={
            "status": status,
            "pushed": result.get("pushed"),
            "commit": result.get("commit_created"),
        },
    )


def cancel_task(session: Session, task: Task) -> None:
    """Request cancellation; drive to a consistent terminal state (JOB-03)."""
    if sm.is_terminal(task.state):
        return  # already final; cancel is idempotent
    set_state(session, task, sm.CANCELED, event_type="task.canceled", payload={"requested": True})
    lease = session.get(TaskLease, task.id)
    if lease is not None:
        session.delete(lease)
    record_audit(
        session,
        action="task.cancel",
        outcome="ok",
        actor_id=task.owner_id,
        resource_id=task.id,
    )


# ---------------------------------------------------------------------------
# Stale-lease recovery (JOB-02)
# ---------------------------------------------------------------------------

def _had_destructive_effect(session: Session, task: Task) -> bool:
    """True if a high-risk/destructive effect may already have happened.

    An approved git_write/external_send/destructive approval means a side effect
    was authorized and possibly executed; a result flagged pushed/commit_created
    confirms it. Either way we must NOT auto re-run it.
    """
    approvals = session.exec(select(Approval).where(Approval.task_id == task.id)).all()
    high_risk = ("git_write", "external_send", "destructive")
    for a in approvals:
        if a.decision == "approved" and a.risk_level in high_risk:
            return True
    result = latest_result(session, task.id)
    if result and (result.get("pushed") or result.get("commit_created")):
        return True
    # A task that requested git_push is treated as destructive-capable.
    requested = _caps_list(task.requested_capabilities)
    return "git_push" in requested


def recover_stale_leases(
    session: Session, settings: Settings, *, liveness_seconds: int | None = None
) -> list[dict]:
    """Recover tasks whose lease expired.

    Rules (BUILD_SPEC §4/§0):
      1. Liveness FIRST — if the worker has heartbeated within the liveness
         window, assume the old process may still be running and do NOT recover.
      2. NEVER blindly re-run a destructive action. If a destructive effect may
         already have happened, the task is failed for human attention rather
         than silently re-queued (no duplicate side effects).
      3. Otherwise re-queue for a fresh attempt (attempt += 1), preserving the
         monotonic event stream.
    """
    liveness = liveness_seconds if liveness_seconds is not None else settings.lease_seconds
    report: list[dict] = []
    leases = session.exec(select(TaskLease)).all()
    for lease in leases:
        if not parse_iso(lease.lease_expiry) < utcnow():
            continue  # lease still valid
        task = session.get(Task, lease.task_id)
        if task is None or sm.is_terminal(task.state):
            session.delete(lease)
            report.append({"task_id": lease.task_id, "action": "cleanup"})
            continue

        worker = session.get(Worker, lease.worker_id)
        # Rule 1: liveness check before any re-execution.
        if worker and worker.last_heartbeat:
            age = (utcnow() - parse_iso(worker.last_heartbeat)).total_seconds()
            if age < liveness:
                report.append({"task_id": task.id, "action": "worker_alive_skip"})
                continue

        # Rule 2: destructive guard.
        if _had_destructive_effect(session, task):
            set_state(
                session,
                task,
                sm.FAILED,
                event_type="task.failed",
                payload={"reason": "stale_lease_destructive_guard"},
            )
            session.delete(lease)
            record_audit(
                session,
                action="task.recover",
                outcome="deny",
                actor_id="system",
                resource_id=task.id,
                detail={"reason": "destructive_guard"},
            )
            report.append({"task_id": task.id, "action": "destructive_guard_failed"})
            continue

        # Rule 3: safe re-queue for a fresh attempt. The (now-expired) lease row
        # is KEPT as the attempt tracker; the next claim bumps attempt from it.
        set_state(
            session,
            task,
            sm.QUEUED,
            event_type="task.queued",
            payload={"recovered": True},
        )
        task.worker_id = None
        session.add(task)
        lease.heartbeat_at = None
        session.add(lease)
        record_audit(
            session,
            action="task.recover",
            outcome="ok",
            actor_id="system",
            resource_id=task.id,
            detail={"attempts_so_far": lease.attempt},
        )
        report.append(
            {"task_id": task.id, "action": "requeued", "attempts_so_far": lease.attempt}
        )
    return report
