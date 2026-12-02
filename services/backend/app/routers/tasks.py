"""Tasks: create (idempotent), list, detail, events (JSON + SSE), worker
events/result, and cancel."""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from sqlmodel import Session

from ..config import Settings, get_settings
from ..db import get_session
from ..logging_config import client_request_id_var, get_logger, log_event, task_id_var
from ..policy import pending_approval_for_task
from ..schemas import (
    ApprovalOut,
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
from ._common import caps, task_out

router = APIRouter(tags=["tasks"])
log = get_logger("tasks")


@router.get("/v1/tasks", response_model=list[dict])
def list_tasks(
    status: str | None = None,
    ctx: DeviceContext = Depends(require_device),
    session: Session = Depends(get_session),
) -> list[dict]:
    rows = service.list_tasks(session, ctx.user, status)
    return [task_out(t).model_dump() for t in rows]


@router.post("/v1/tasks")
def create_task(
    body: TaskCreate,
    ctx: DeviceContext = Depends(require_device),
    session: Session = Depends(get_session),
) -> JSONResponse:
    client_request_id_var.set(body.client_request_id)
    result = service.create_task(session, ctx.user, body)
    task_id_var.set(result.task.id)
    session.commit()
    log_event(
        log, 20, "task.create",
        task_id=result.task.id, created=result.created,
        client_request_id=body.client_request_id,
    )
    payload = task_out(result.task).model_dump()
    return JSONResponse(status_code=201 if result.created else 200, content=payload)


def _task_detail(session: Session, task) -> TaskDetail:
    result = service.latest_result(session, task.id)
    pending = pending_approval_for_task(session, task.id)
    pending_out = None
    if pending is not None:
        pending_out = ApprovalOut(
            id=pending.id, task_id=pending.task_id, action_summary=pending.action_summary,
            action_hash=pending.action_hash, risk_level=pending.risk_level,
            expires_at=pending.expires_at, nonce=pending.nonce,
            decision=pending.decision, decided_at=pending.decided_at,
        )
    base = task_out(task).model_dump()
    return TaskDetail(
        **base,
        latest_sequence=service.latest_sequence(session, task.id),
        granted_capabilities=caps(task.granted_capabilities),
        result=CodingResult(**result) if result else None,
        pending_approval=pending_out,
        branch=(result or {}).get("branch"),
    )


@router.get("/v1/tasks/{id}", response_model=TaskDetail)
def get_task(
    id: str,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
) -> TaskDetail:
    # Device owner OR the worker executing this task may read its state.
    task = service.get_owned_task(session, id, _OwnerShim(principal.user_id))
    if principal.worker is not None and task.worker_id not in (None, principal.worker.id):
        from ..errors import forbidden

        raise forbidden("Task assigned to another worker")
    return _task_detail(session, task)


@router.get("/v1/tasks/{id}/events")
def get_events(
    id: str,
    request: Request,
    after: int = 0,
    ctx: DeviceContext = Depends(require_device),
    session: Session = Depends(get_session),
):
    task = service.get_owned_task(session, id, ctx.user)
    events = service.get_events(session, task.id, after)
    accept = request.headers.get("accept", "")
    if "text/event-stream" in accept:
        def gen():
            for ev in events:
                yield f"id: {ev['sequence']}\nevent: {ev['type']}\ndata: {json.dumps(ev)}\n\n"
            # Bounded stream for offline/test use; a real server stays open.
            yield ": end-of-stream\n\n"

        return StreamingResponse(gen(), media_type="text/event-stream")
    return JSONResponse(content=events)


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
) -> TaskDetail:
    task = service.get_owned_task(session, id, _worker_as_owner(ctx))
    _assert_worker_owns(task, ctx)
    service.submit_result(session, task, body.model_dump(), settings)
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
    from ..errors import forbidden

    # Worker may only touch tasks of its own user AND assigned to it (or unassigned).
    if task.worker_id not in (None, ctx.worker.id):
        raise forbidden("Task assigned to another worker")
