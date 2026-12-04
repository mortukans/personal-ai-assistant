"""Tasks: create (idempotent), list, detail, events (JSON + SSE), worker
events/result, and cancel."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from sqlmodel import Session
from starlette.concurrency import run_in_threadpool

from ..assistant import answer_query
from ..config import Settings, get_settings
from ..db import Task, get_engine, get_session
from ..errors import forbidden, payload_too_large, validation
from ..logging_config import client_request_id_var, get_logger, log_event, task_id_var
from ..policy import last_approval_for_task, pending_approval_for_task
from ..schemas import (
    ApprovalOut,
    ArtifactMeta,
    CodingResult,
    EventCreate,
    EventOut,
    TaskCreate,
    TaskDetail,
)
from ..security import (
    DeviceContext,
    Principal,
    WorkerContext,
    require_device,
    require_principal,
    require_worker,
)
from ..tasks import service
from ..tasks import state_machine as sm
from ._common import caps, task_out

router = APIRouter(tags=["tasks"])
log = get_logger("tasks")

SSE_POLL_SECONDS = 1.0
SSE_HEARTBEAT_SECONDS = 15.0


@router.get("/v1/tasks", response_model=list[dict])
def list_tasks(
    response: Response,
    status: str | None = None,
    limit: int = Query(
        default=service.TASK_LIST_DEFAULT_LIMIT, ge=1, le=service.TASK_LIST_MAX_LIMIT
    ),
    before: str | None = Query(default=None, max_length=64),
    ctx: DeviceContext = Depends(require_device),
    session: Session = Depends(get_session),
) -> list[dict]:
    """The owner's tasks, newest first (BUILD_SPEC §14).

    ``limit`` defaults to 50 (max 200). ``before`` is a ``created_at`` cursor:
    only tasks created strictly earlier are returned. When a full page came
    back, ``X-Next-Before`` carries the cursor for the next page.
    """
    rows = service.list_tasks(session, ctx.user, status, limit=limit, before=before)
    if len(rows) == limit:
        response.headers["X-Next-Before"] = rows[-1].created_at
    return [task_out(t).model_dump() for t in rows]


@router.post("/v1/tasks")
async def create_task(
    body: TaskCreate,
    ctx: DeviceContext = Depends(require_device),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> JSONResponse:
    """Create a task idempotently.

    ``coding.request`` is queued for the project's worker. ``assistant.query`` is
    answered inline by the chat provider and finalized ``completed`` right here
    (BUILD_SPEC §13): it is never queued, never claimed.
    """
    client_request_id_var.set(body.client_request_id)
    inline = body.task_type == "assistant.query"
    result = service.create_task(session, ctx.user, body, enqueue=not inline)
    task_id_var.set(result.task.id)
    if inline and result.created:
        await answer_query(session, result.task, settings)
    session.commit()
    log_event(
        log, 20, "task.create",
        task_id=result.task.id, created=result.created,
        client_request_id=body.client_request_id,
    )
    payload = task_out(result.task).model_dump()
    return JSONResponse(status_code=201 if result.created else 200, content=payload)


def _approval_out(a) -> ApprovalOut | None:
    if a is None:
        return None
    return ApprovalOut(
        id=a.id, task_id=a.task_id, action_summary=a.action_summary,
        action_hash=a.action_hash, risk_level=a.risk_level,
        expires_at=a.expires_at, nonce=a.nonce,
        decision=a.decision, decided_at=a.decided_at, decided_by=a.decided_by,
    )


def _task_detail(session: Session, task) -> TaskDetail:
    result = service.latest_result(session, task.id)
    base = task_out(task).model_dump()
    return TaskDetail(
        **base,
        latest_sequence=service.latest_sequence(session, task.id),
        granted_capabilities=caps(task.granted_capabilities),
        result=CodingResult(**result) if result else None,
        pending_approval=_approval_out(pending_approval_for_task(session, task.id)),
        last_approval=_approval_out(last_approval_for_task(session, task.id)),
        branch=(result or {}).get("branch"),
        artifacts=_artifact_list(session, task.id),
    )


def _artifact_list(session: Session, task_id: str) -> list[ArtifactMeta]:
    rows = service.list_artifacts(session, task_id)
    return [ArtifactMeta(**service.artifact_meta(a)) for a in rows]


def _readable_task(session: Session, id: str, principal: Principal) -> Task:
    """Device owner OR the worker executing this task may read it."""
    task = service.get_owned_task(session, id, _OwnerShim(principal.user_id))
    if principal.worker is not None and task.worker_id not in (None, principal.worker.id):
        raise forbidden("Task assigned to another worker")
    return task


@router.get("/v1/tasks/{id}", response_model=TaskDetail)
def get_task(
    id: str,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
) -> TaskDetail:
    task = _readable_task(session, id, principal)
    return _task_detail(session, task)


# --- artifacts (Phase 3) -------------------------------------------------------

@router.get("/v1/tasks/{id}/artifacts", response_model=list[ArtifactMeta])
def list_artifacts(
    id: str,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
) -> list[ArtifactMeta]:
    task = _readable_task(session, id, principal)
    return _artifact_list(session, task.id)


@router.post("/v1/tasks/{id}/artifacts", response_model=ArtifactMeta, status_code=201)
async def upload_artifact(
    id: str,
    request: Request,
    kind: str,
    name: str | None = None,
    ctx: WorkerContext = Depends(require_worker),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> ArtifactMeta:
    """Store an artifact's raw bytes for a task the worker is executing.

    The body is opaque and untrusted: it is hashed and written to the blob
    store as-is, never parsed. Bodies over ``ARTIFACT_MAX_BYTES`` are a 413.
    Identical bytes re-uploaded for the same task+kind return the existing
    artifact (201 either way), so a retried upload is safe.
    """
    task = service.get_owned_task(session, id, _worker_as_owner(ctx))
    _assert_worker_owns(task, ctx)
    if kind not in service.ARTIFACT_KINDS:
        raise validation(f"kind must be one of {', '.join(service.ARTIFACT_KINDS)}")
    safe_name = service.sanitize_artifact_name(kind, name)
    cap = settings.artifact_max_bytes
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > cap:
        raise payload_too_large(f"Artifact exceeds {cap} bytes")
    data = await request.body()
    if len(data) > cap:
        raise payload_too_large(f"Artifact exceeds {cap} bytes")
    row, created = await run_in_threadpool(
        service.store_artifact, session, task, kind=kind, name=safe_name, data=data
    )
    session.commit()
    log_event(
        log, 20, "artifact.upload",
        task_id=task.id, artifact_id=row.id, kind=kind, size=len(data), created=created,
    )
    return ArtifactMeta(**service.artifact_meta(row))


@router.get("/v1/tasks/{id}/artifacts/{artifact_id}")
def download_artifact(
    id: str,
    artifact_id: str,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
) -> Response:
    """Return the artifact's bytes verbatim (owner- and task-scoped).

    The content is untrusted; it is served inline as text with ``nosniff`` so a
    browser never interprets a diff or log as anything else.
    """
    task = _readable_task(session, id, principal)
    row = service.get_task_artifact(session, task.id, artifact_id)
    data = service.artifact_bytes(row)
    media_type = service.ARTIFACT_MEDIA_TYPES.get(row.kind, "text/plain; charset=utf-8")
    return Response(
        content=data,
        media_type=media_type,
        headers={
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": f'inline; filename="{row.name}"',
            "Cache-Control": "private, no-store",
        },
    )


def sse_frame(ev: dict) -> str:
    return f"id: {ev['sequence']}\nevent: {ev['type']}\ndata: {json.dumps(ev)}\n\n"


def _read_tail(task_id: str, after: int) -> tuple[list[dict], bool]:
    """(new events after cursor, task is terminal) — one short-lived session."""
    with Session(get_engine()) as session:
        task = session.get(Task, task_id)
        terminal = task is None or sm.is_terminal(task.state)
        events = service.get_events(session, task_id, after)
        return events, terminal


async def sse_tail(
    task_id: str,
    after: int,
    *,
    poll_seconds: float = SSE_POLL_SECONDS,
    heartbeat_seconds: float = SSE_HEARTBEAT_SECONDS,
    is_disconnected: Callable[[], Awaitable[bool]] | None = None,
) -> AsyncIterator[str]:
    """Send events after the cursor, then tail new ones until the task is terminal.

    Each DB read runs in the threadpool in a fresh session; between reads the
    generator awaits, so the event loop is never blocked. A ``: keepalive``
    comment goes out every ``heartbeat_seconds`` of silence. The stream ends
    once the task is terminal (after its final events were sent) or the client
    disconnects.
    """
    cursor = after
    last_sent = time.monotonic()
    while True:
        events, terminal = await run_in_threadpool(_read_tail, task_id, cursor)
        for ev in events:
            cursor = ev["sequence"]
            last_sent = time.monotonic()
            yield sse_frame(ev)
        if terminal:
            return
        if is_disconnected is not None and await is_disconnected():
            return
        if time.monotonic() - last_sent >= heartbeat_seconds:
            last_sent = time.monotonic()
            yield ": keepalive\n\n"
        await asyncio.sleep(poll_seconds)


@router.get("/v1/tasks/{id}/events")
async def get_events(
    id: str,
    request: Request,
    after: int = 0,
    ctx: DeviceContext = Depends(require_device),
    session: Session = Depends(get_session),
):
    task = service.get_owned_task(session, id, ctx.user)
    accept = request.headers.get("accept", "")
    if "text/event-stream" in accept:
        session.rollback()  # release the auth session's connection for the stream
        return StreamingResponse(
            sse_tail(task.id, after, is_disconnected=request.is_disconnected),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
    return JSONResponse(content=service.get_events(session, task.id, after))


@router.post("/v1/tasks/{id}/events", response_model=EventOut, status_code=201)
def append_event(
    id: str,
    body: EventCreate,
    ctx: WorkerContext = Depends(require_worker),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> EventOut:
    task = service.get_owned_task(session, id, _worker_as_owner(ctx))
    _assert_worker_owns(task, ctx)
    ev = service.append_worker_event(session, task, body.type, body.payload, settings)
    session.commit()
    return EventOut(**service.event_to_dict(ev))


@router.post("/v1/tasks/{id}/result", response_model=TaskDetail)
def submit_result(
    id: str,
    body: CodingResult,
    ctx: WorkerContext = Depends(require_worker),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> TaskDetail:
    """Finalize a task from the worker's machine-verified result.

    Honours ``Idempotency-Key``: a repeat for the same task returns the same
    detail and stores nothing new. A result for an already-terminal task is
    likewise a no-op. Only this route finalizes a task (no false success).
    """
    task = service.get_owned_task(session, id, _worker_as_owner(ctx))
    _assert_worker_owns(task, ctx)
    service.submit_result(
        session, task, body.model_dump(), settings, idempotency_key=idempotency_key
    )
    session.commit()
    return _task_detail(session, task)


@router.post("/v1/tasks/{id}/cancel", status_code=202)
def cancel_task(
    id: str,
    ctx: DeviceContext = Depends(require_device),
    session: Session = Depends(get_session),
) -> Response:
    task = service.get_owned_task(session, id, ctx.user)
    service.cancel_task(session, task)
    session.commit()
    return Response(status_code=202)


# --- worker-ownership helpers ------------------------------------------------

class _OwnerShim:
    """Adapts a WorkerContext to the owner-scope check used by get_owned_task."""

    def __init__(self, user_id: str) -> None:
        self.id = user_id


def _worker_as_owner(ctx: WorkerContext):
    return _OwnerShim(ctx.user_id)


def _assert_worker_owns(task, ctx: WorkerContext) -> None:
    # Worker may only touch tasks of its own user AND assigned to it (or unassigned).
    if task.worker_id not in (None, ctx.worker.id):
        raise forbidden("Task assigned to another worker")
