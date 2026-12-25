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
from datetime import timedelta

from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, func, select

from ..audit import record_audit
from ..blobs import get_blob_store
from ..config import Settings
from ..db import (
    Approval,
    Artifact,
    Project,
    ResultIdempotency,
    Task,
    TaskEvent,
    TaskLease,
    User,
    Worker,
)
from ..errors import conflict, forbidden, not_found, validation
from ..ids import iso, iso_in, new_id, parse_iso
from ..ids import now as utcnow
from ..policy import grant_capabilities, risk_for_capabilities
from ..push import NOTIFY_STATES, notify_owner
from . import state_machine as sm

DEFAULT_MAX_RUNTIME_SECONDS = 1800

# ---------------------------------------------------------------------------
# Events
# ---------------------------------------------------------------------------

def _allocate_seq(session: Session, task_id: str) -> int:
    """Atomically allocate the next event sequence for a task.

    ``tasks.next_seq`` is bumped with a single ``UPDATE ... RETURNING`` inside
    the caller's transaction, so the allocation can never collide and never
    requires a rollback that would discard a state change recorded alongside.
    """
    stmt = (
        update(Task.__table__)
        .where(Task.__table__.c.id == task_id)
        .values(next_seq=Task.__table__.c.next_seq + 1)
        .returning(Task.__table__.c.next_seq)
    )
    seq = session.execute(stmt).scalar_one_or_none()
    if seq is None:
        raise not_found("Task not found")
    # Keep an already-loaded ORM instance in step with the row.
    loaded = session.get(Task, task_id)
    if loaded is not None:
        session.expire(loaded, ["next_seq"])
    return int(seq)


def emit_event(
    session: Session, task_id: str, type_: str, payload: dict | None = None
) -> TaskEvent:
    """Append an event with the next monotonic sequence for this task."""
    payload = payload or {}
    seq = _allocate_seq(session, task_id)
    ev = TaskEvent(
        id=new_id(),
        task_id=task_id,
        seq=seq,
        kind=type_,
        payload_ref=json.dumps(payload),
        created_at=iso(),
    )
    session.add(ev)
    session.flush()
    return ev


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
    if new_state in NOTIFY_STATES:
        # Silent push on awaiting_approval and every terminal state (§14).
        # notify_owner never raises; the caller's commit persists any cleared token.
        notify_owner(session, task.owner_id, reason=f"task.{new_state}")


# ---------------------------------------------------------------------------
# Creation (idempotent)
# ---------------------------------------------------------------------------

@dataclass
class CreateResult:
    task: Task
    created: bool


def _caps_list(raw: str | None) -> list[str]:
    return json.loads(raw) if raw else []


def _same_payload(task: Task, body) -> bool:
    """True if a replayed create matches the stored task's logical payload."""
    return (
        (task.instruction or "") == (body.instruction or "")
        and task.project_id == body.project_id
        # The claim fills in worker_id, so a replay that named no worker still matches.
        and (body.worker_id is None or task.worker_id in (None, body.worker_id))
        and task.type == body.task_type
        and sorted(_caps_list(task.requested_capabilities))
        == sorted(body.requested_capabilities)
    )


def _validate_create_ownership(session: Session, owner: User, body) -> None:
    """project_id / worker_id must belong to the caller (403, no metadata leak)."""
    project = None
    if body.project_id:
        project = session.get(Project, body.project_id)
        if project is None or project.owner_id != owner.id:
            raise forbidden("You do not own this project")
    if body.worker_id:
        worker = session.get(Worker, body.worker_id)
        if worker is None or worker.user_id != owner.id:
            raise forbidden("You do not own this worker")
        if project is not None and project.worker_id != body.worker_id:
            raise validation("worker_id does not match the project's worker")


def create_task(
    session: Session, owner: User, body, *, enqueue: bool = True
) -> CreateResult:
    """Create a task idempotently keyed on (owner_id, client_request_id).

    ``enqueue=False`` stops at ``validated`` (no ``task.queued`` event, never
    claimable): the inline-answer path for ``assistant.query`` (§13), which the
    caller finalizes with :func:`finalize_answer`.
    """
    existing = session.exec(
        select(Task).where(
            Task.owner_id == owner.id,
            Task.idempotency_key == body.client_request_id,
        )
    ).first()
    if existing is not None:
        if not _same_payload(existing, body):
            raise conflict("client_request_id reused with a different payload")
        return CreateResult(task=existing, created=False)

    _validate_create_ownership(session, owner, body)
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
    if enqueue:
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


def finalize_answer(
    session: Session, task: Task, *, answer: str | None, provider: str, model: str,
    error: str | None = None,
) -> dict:
    """Finalize an inline-answered ``assistant.query`` task (BUILD_SPEC §13).

    Emits ``task.answered`` and completes the task with the fixed result shape;
    when the provider failed (``answer`` is None) the task is ``failed`` with the
    error, never left dangling. Returns the stored result.
    """
    ok = answer is not None
    result = {
        "task_id": task.id,
        "status": "completed" if ok else "failed",
        "project_id": task.project_id,
        "branch": None,
        "summary": answer,
        "files_changed": [],
        "test_results": [],
        "review_required": False,
        "artifacts": [],
        "commit_created": False,
        "pushed": False,
        "error": None if ok else (error or "chat provider failed"),
    }
    _store_result(session, task, result)
    if ok:
        emit_event(session, task.id, "task.answered", {"provider": provider, "model": model})
        set_state(session, task, sm.COMPLETED, event_type="task.completed",
                  payload={"review_required": False})
    else:
        set_state(session, task, sm.FAILED, event_type="task.failed",
                  payload={"error": result["error"]})
    record_audit(
        session, action="task.answer", outcome="ok" if ok else "error",
        actor_id="system", resource_id=task.id, detail={"provider": provider, "model": model},
    )
    return result


TASK_LIST_DEFAULT_LIMIT = 50
TASK_LIST_MAX_LIMIT = 200


def list_tasks(
    session: Session,
    owner: User,
    status: str | None,
    *,
    limit: int = TASK_LIST_DEFAULT_LIMIT,
    before: str | None = None,
) -> list[Task]:
    """The owner's tasks, newest first, keyset-paginated on ``created_at``.

    ``before`` is the ``created_at`` of the last task of the previous page
    (``X-Next-Before``); only tasks created strictly earlier are returned.
    """
    limit = max(1, min(limit, TASK_LIST_MAX_LIMIT))
    stmt = select(Task).where(Task.owner_id == owner.id)
    if status:
        stmt = stmt.where(Task.state == status)
    if before:
        stmt = stmt.where(Task.created_at < before)
    stmt = stmt.order_by(Task.created_at.desc(), Task.id.desc()).limit(limit)
    return list(session.exec(stmt).all())


def get_owned_task(session: Session, task_id: str, owner: User) -> Task:
    """Fetch a task enforcing owner scope: cross-user -> 403, missing -> 404."""
    task = session.get(Task, task_id)
    if task is None:
        raise not_found("Task not found")
    if task.owner_id != owner.id:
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


def queued_candidates(session: Session, worker: Worker) -> list[tuple[str, str | None]]:
    """(task_id, project_id) of queued tasks this worker may claim, oldest first.

    A task bound to a project is claimable only by that project's worker; an
    unbound task is claimable by any worker of the owner (or the one it names).
    Only ``coding.request`` tasks are ever claimable: ``assistant.query`` is
    answered inline and never queued (§13; filtered here as defence in depth).
    """
    stmt = (
        select(Task.id, Task.project_id, Task.worker_id)
        .where(
            Task.owner_id == worker.user_id,
            Task.state == sm.QUEUED,
            Task.type == "coding.request",
        )
        .order_by(Task.created_at)
    )
    out: list[tuple[str, str | None]] = []
    for task_id, project_id, bound_worker in session.exec(stmt).all():
        if project_id:
            project = session.get(Project, project_id)
            if project is None or project.worker_id != worker.id:
                continue
        elif bound_worker not in (None, worker.id):
            continue
        out.append((task_id, project_id))
    return out


def atomic_claim(session: Session, task_id: str, worker_id: str) -> bool:
    """``UPDATE tasks SET state='claimed' ... WHERE id=? AND state='queued'``.

    Exactly one caller wins a race for the same task: the loser sees rowcount 0.
    """
    sm.assert_transition(sm.QUEUED, sm.CLAIMED)
    now = iso()
    stmt = (
        update(Task.__table__)
        .where(Task.__table__.c.id == task_id, Task.__table__.c.state == sm.QUEUED)
        .values(state=sm.CLAIMED, worker_id=worker_id, claimed_at=now, updated_at=now)
    )
    won = session.execute(stmt).rowcount == 1
    loaded = session.get(Task, task_id)
    if loaded is not None:
        session.expire(loaded)
    return won


def claim_next_task(session: Session, worker: Worker, settings: Settings) -> ClaimOutcome | None:
    """Claim the oldest claimable queued task for this worker, creating a lease."""
    for task_id, _project_id in queued_candidates(session, worker):
        if not atomic_claim(session, task_id, worker.id):
            continue  # lost the race for this one; try the next candidate
        task = session.get(Task, task_id)
        emit_event(session, task.id, "task.claimed", {"worker_id": worker.id})
        # A fresh queued task should not already hold a lease; recovery re-queues
        # only after clearing the old lease. Guard anyway.
        existing_lease = session.get(TaskLease, task.id)
        attempt = (existing_lease.attempt if existing_lease else 0) + 1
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

    Terminal event types (``task.completed`` / ``task.failed`` /
    ``task.canceled``) are stored but NEVER change state: only ``submit_result``
    finalizes a task, so a lost result POST can never leave a false success.

    An ``task.awaiting_approval`` event whose payload names a capability in the
    approval-required set creates a fresh, scoped Approval (never implied by the
    original task submission).
    """
    from ..policy import create_approval  # local import avoids a cycle

    if type_ not in sm.EVENT_TYPES:
        raise validation(f"Unknown event type {type_!r}")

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
    data = json.dumps(result).encode("utf-8")
    key, digest = store.put(data, kind="result")
    session.add(
        Artifact(
            id=new_id(),
            task_id=task.id,
            kind="result",
            name="result.json",
            size=len(data),
            storage_key=key,
            content_hash=digest,
            created_at=iso(),
        )
    )


# ---------------------------------------------------------------------------
# Artifacts (Phase 3): the diff and command logs the worker uploads
# ---------------------------------------------------------------------------

ARTIFACT_KINDS = ("diff", "log")
# The result JSON is stored as an artifact too, but it is internal: it is
# surfaced through TaskDetail.result, never listed or downloadable as a file.
_INTERNAL_ARTIFACT_KINDS = ("result",)
ARTIFACT_MEDIA_TYPES = {
    "diff": "text/x-diff; charset=utf-8",
    "log": "text/plain; charset=utf-8",
}
_ARTIFACT_NAME_MAX = 128


def default_artifact_name(kind: str) -> str:
    return "patch.diff" if kind == "diff" else f"{kind}.txt"


def sanitize_artifact_name(kind: str, name: str | None) -> str:
    """A plain file name, safe to echo in a Content-Disposition header.

    The worker supplies the name; it is untrusted. Anything that is not a
    simple file name (path separators, control characters, quotes, leading
    dots, over-long) is a 422 rather than silently rewritten, so a client
    bug is visible instead of producing a surprising name.
    """
    if name is None or name == "":
        return default_artifact_name(kind)
    if (
        len(name) > _ARTIFACT_NAME_MAX
        or name.startswith(".")
        or any(c in name for c in '/\\"\r\n\t')
        or any(ord(c) < 32 or ord(c) == 127 for c in name)
        or not all(c.isalnum() or c in "._-" for c in name)
    ):
        raise validation("name must be a plain file name ([A-Za-z0-9._-], not starting with '.')")
    return name


def store_artifact(
    session: Session, task: Task, *, kind: str, name: str, data: bytes
) -> tuple[Artifact, bool]:
    """Store uploaded bytes content-addressed and record an Artifact row.

    Returns ``(artifact, created)``. A re-upload of identical bytes for the same
    task and kind returns the existing row (idempotent retries), so the worker
    may retry without creating duplicates. The bytes are opaque: nothing here
    parses or interprets them.
    """
    if kind not in ARTIFACT_KINDS:
        raise validation(f"kind must be one of {', '.join(ARTIFACT_KINDS)}")
    store = get_blob_store()
    key, digest = store.put(data, kind=kind)
    existing = session.exec(
        select(Artifact).where(
            Artifact.task_id == task.id,
            Artifact.kind == kind,
            Artifact.content_hash == digest,
        )
    ).first()
    if existing is not None:
        return existing, False
    row = Artifact(
        id=new_id(),
        task_id=task.id,
        kind=kind,
        name=name,
        size=len(data),
        storage_key=key,
        content_hash=digest,
        created_at=iso(),
    )
    session.add(row)
    session.flush()
    record_audit(
        session,
        action="artifact.upload",
        outcome="ok",
        actor_id=task.worker_id,
        resource_id=task.id,
        detail={"artifact_id": row.id, "kind": kind, "name": name, "size": len(data)},
    )
    return row, True


def list_artifacts(session: Session, task_id: str) -> list[Artifact]:
    """A task's client-visible artifacts (diff, logs) oldest first."""
    return list(
        session.exec(
            select(Artifact)
            .where(
                Artifact.task_id == task_id,
                Artifact.kind.not_in(_INTERNAL_ARTIFACT_KINDS),
            )
            .order_by(Artifact.created_at, Artifact.id)
        ).all()
    )


def get_task_artifact(session: Session, task_id: str, artifact_id: str) -> Artifact:
    """An artifact of THIS task: anything else (other task, internal kind) is a 404."""
    row = session.get(Artifact, artifact_id)
    if row is None or row.task_id != task_id or row.kind in _INTERNAL_ARTIFACT_KINDS:
        raise not_found("Artifact not found")
    return row


def artifact_meta(row: Artifact) -> dict:
    return {
        "id": row.id,
        "task_id": row.task_id,
        "kind": row.kind,
        "name": row.name,
        "size": row.size,
        "content_hash": row.content_hash,
        "created_at": row.created_at,
    }


def artifact_bytes(row: Artifact) -> bytes:
    return get_blob_store().get(row.storage_key)


def latest_result(session: Session, task_id: str) -> dict | None:
    rows = session.exec(
        select(Artifact)
        .where(Artifact.task_id == task_id, Artifact.kind == "result")
        .order_by(Artifact.created_at)
    ).all()
    if not rows:
        return None
    return json.loads(get_blob_store().get(rows[-1].storage_key).decode("utf-8"))


def submit_result(
    session: Session,
    task: Task,
    result: dict,
    settings: Settings,
    *,
    idempotency_key: str | None = None,
) -> bool:
    """Record a worker-submitted, machine-verified result and finalize state.

    Returns True if this call finalized the task. A repeated ``Idempotency-Key``
    for the same task, or a result for an already-terminal task, stores nothing
    new and returns False (the caller still answers with the current detail).
    """
    if idempotency_key:
        seen = session.get(ResultIdempotency, (task.id, idempotency_key))
        if seen is not None:
            return False
        session.add(
            ResultIdempotency(task_id=task.id, key=idempotency_key, recorded_at=iso())
        )
    if sm.is_terminal(task.state):
        # Idempotent: a duplicate/late result submission does not re-finalize.
        return False

    status = result.get("status", "completed")
    target = {
        "completed": sm.COMPLETED,
        "failed": sm.FAILED,
        "canceled": sm.CANCELED,
    }.get(status, sm.COMPLETED)
    # Check the transition BEFORE storing anything: a result for a task that
    # cannot be finalized from its current state (e.g. still queued) is a 409
    # and leaves no artifact behind.
    pre_state = task.state
    if pre_state in (sm.CLAIMED, sm.AWAITING_APPROVAL):
        # Worker may submit directly from claimed/awaiting without a running ping.
        sm.assert_transition(pre_state, sm.RUNNING)
        pre_state = sm.RUNNING
    sm.assert_transition(pre_state, target)
    _store_result(session, task, result)
    if task.state != pre_state:
        set_state(session, task, sm.RUNNING, event_type="task.started", payload={})
    event_type = {
        sm.COMPLETED: "task.completed",
        sm.FAILED: "task.failed",
        sm.CANCELED: "task.canceled",
    }[target]
    # The worker may already have posted the same (informational) terminal event just
    # before submitting the result; don't write it twice into the stream.
    last_kind = session.exec(
        select(TaskEvent.kind)
        .where(TaskEvent.task_id == task.id)
        .order_by(TaskEvent.seq.desc())
        .limit(1)
    ).first()
    set_state(
        session,
        task,
        target,
        event_type=None if last_kind == event_type else event_type,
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
    return True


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
        # Rule 1: liveness check before any re-execution. A revoked worker is
        # rejected at every route from the moment of revocation (its heartbeat
        # path stops it), so its last heartbeat no longer counts as liveness.
        if worker and worker.revoked_at is None and worker.last_heartbeat:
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
        # Works from claimed, running AND awaiting_approval (§10 recovery edges).
        report_from = task.state
        set_state(
            session,
            task,
            sm.QUEUED,
            event_type="task.queued",
            payload={"recovered": True, "from_state": report_from},
        )
        task.worker_id = None
        task.claimed_at = None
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


# ---------------------------------------------------------------------------
# Scheduler backstops (BUILD_SPEC §10): queued TTL and max-runtime expiry
# ---------------------------------------------------------------------------

def _expire(session: Session, task: Task, reason: str, detail: dict) -> None:
    set_state(
        session, task, sm.EXPIRED, event_type="task.expired", payload={"reason": reason, **detail}
    )
    lease = session.get(TaskLease, task.id)
    if lease is not None:
        session.delete(lease)
    record_audit(
        session, action="task.expire", outcome="ok", actor_id="system",
        resource_id=task.id, detail={"reason": reason, **detail},
    )


def expire_worker_leases(session: Session, worker_id: str) -> int:
    """Expire every lease a worker holds so the next scheduler tick recovers them.

    Used when the owner revokes the worker (BUILD_SPEC §14): its claimed/running
    tasks go back to ``queued`` through the normal stale-lease path (liveness is
    void for a revoked worker; the destructive guard still applies).
    """
    past = iso(utcnow() - timedelta(seconds=1))
    count = 0
    for lease in session.exec(select(TaskLease).where(TaskLease.worker_id == worker_id)).all():
        lease.lease_expiry = past
        session.add(lease)
        count += 1
    return count


def expire_queued_tasks(session: Session, settings: Settings) -> list[str]:
    """Expire ``queued`` tasks older than ``queued_ttl_seconds``."""
    cutoff = iso(utcnow() - timedelta(seconds=settings.queued_ttl_seconds))
    rows = session.exec(
        select(Task).where(Task.state == sm.QUEUED, Task.created_at < cutoff)
    ).all()
    expired: list[str] = []
    for task in rows:
        _expire(session, task, "queued_ttl", {"ttl_seconds": settings.queued_ttl_seconds})
        expired.append(task.id)
    return expired


def expire_overrun_tasks(session: Session, settings: Settings) -> list[str]:
    """Expire claimed/running tasks past ``max_runtime_seconds + runtime_grace``.

    Server-side backstop for a worker that ignores its runtime cap. The lease
    is deleted so the task cannot be recovered into another attempt. Tasks in
    ``awaiting_approval`` are skipped (the approval TTL bounds that wait), and a
    task that came back from an approval decision is measured from
    ``resumed_at`` so the time spent waiting never counts as runtime (§13).
    """
    now = utcnow()
    rows = session.exec(
        select(Task).where(Task.state.in_((sm.CLAIMED, sm.RUNNING)))
    ).all()
    expired: list[str] = []
    for task in rows:
        started = task.resumed_at or task.claimed_at or task.updated_at
        cap = (task.max_runtime_seconds or DEFAULT_MAX_RUNTIME_SECONDS)
        deadline = parse_iso(started) + timedelta(seconds=cap + settings.runtime_grace_seconds)
        if now <= deadline:
            continue
        _expire(
            session, task, "max_runtime",
            {"max_runtime_seconds": cap, "grace_seconds": settings.runtime_grace_seconds},
        )
        expired.append(task.id)
    return expired
