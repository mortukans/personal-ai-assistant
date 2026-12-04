"""Workers: list, pairing, heartbeat, and the long-poll claim of the next task."""

from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends, Response
from sqlmodel import Session, select
from starlette.concurrency import run_in_threadpool

from ..audit import record_audit
from ..config import Settings, get_settings
from ..db import PairingCode, Worker, get_engine, get_session
from ..errors import conflict, forbidden, not_found
from ..ids import is_past, iso, iso_in, new_id, normalize_code, pairing_challenge
from ..schemas import (
    ClaimedTask,
    HeartbeatOut,
    WorkerOut,
    WorkerPairFinish,
    WorkerPairFinishOut,
    WorkerPairStartOut,
)
from ..security import (
    DeviceContext,
    WorkerContext,
    issue_worker_token,
    require_device,
    require_worker,
)
from ..tasks import service
from ._common import caps, task_out

router = APIRouter(tags=["workers"])

# Long-poll bounds for GET /v1/workers/next-task (BUILD_SPEC §10).
NEXT_TASK_WAIT_DEFAULT = 20
NEXT_TASK_WAIT_MAX = 25
NEXT_TASK_POLL_SECONDS = 1.0


def _is_online(worker: Worker, settings: Settings) -> bool:
    if not worker.last_heartbeat or worker.revoked_at:
        return False
    from ..ids import now, parse_iso

    return (now() - parse_iso(worker.last_heartbeat)).total_seconds() < settings.lease_seconds * 2


@router.get("/v1/workers", response_model=list[WorkerOut])
def list_workers(
    ctx: DeviceContext = Depends(require_device),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> list[WorkerOut]:
    rows = session.exec(select(Worker).where(Worker.user_id == ctx.user.id)).all()
    return [
        WorkerOut(
            id=w.id, name=w.name, platform=w.platform,
            capabilities=caps(w.capabilities), last_heartbeat=w.last_heartbeat,
            online=_is_online(w, settings), revoked_at=w.revoked_at,
        )
        for w in rows
    ]


@router.post("/v1/workers/pair/start", response_model=WorkerPairStartOut)
def worker_pair_start(
    ctx: DeviceContext = Depends(require_device),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> WorkerPairStartOut:
    challenge = pairing_challenge()
    row = PairingCode(
        code=challenge, user_id=ctx.user.id, kind="worker",
        expires_at=iso_in(settings.pairing_ttl), consumed_at=None,
    )
    session.add(row)
    record_audit(session, action="worker.pair.start", outcome="ok", actor_id=ctx.device.id)
    session.commit()
    return WorkerPairStartOut(pairing_challenge=challenge, expires_at=row.expires_at)


@router.post("/v1/workers/pair/finish", response_model=WorkerPairFinishOut)
def worker_pair_finish(
    body: WorkerPairFinish,
    session: Session = Depends(get_session),
) -> WorkerPairFinishOut:
    code = session.get(PairingCode, normalize_code(body.pairing_challenge))
    if code is None or code.kind != "worker":
        raise not_found("Unknown pairing challenge")
    if code.consumed_at is not None:
        raise conflict("Pairing challenge already used")
    if is_past(code.expires_at):
        raise conflict("Pairing challenge expired")
    worker = Worker(
        id=new_id(), user_id=code.user_id, name=body.name, platform=body.platform,
        capabilities=json.dumps(body.capabilities), last_heartbeat=None,
    )
    session.add(worker)
    code.consumed_at = iso()
    session.add(code)
    token = issue_worker_token(session, worker)
    record_audit(session, action="worker.pair.finish", outcome="ok", actor_id=worker.id)
    session.commit()
    return WorkerPairFinishOut(worker_id=worker.id, worker_token=token)


@router.post("/v1/workers/{worker_id}/heartbeat", response_model=HeartbeatOut)
def heartbeat(
    worker_id: str,
    ctx: WorkerContext = Depends(require_worker),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> HeartbeatOut:
    # A worker token may only heartbeat its own worker id.
    if worker_id != ctx.worker.id:
        raise forbidden("Worker id mismatch")
    service.heartbeat(session, ctx.worker, settings)
    session.commit()
    return HeartbeatOut(ok=True)


def _claim_once(worker_id: str, settings: Settings) -> ClaimedTask | None:
    """One claim attempt in its own short-lived session (runs in a thread)."""
    with Session(get_engine()) as session:
        worker = session.get(Worker, worker_id)
        if worker is None or worker.revoked_at is not None:
            return None
        outcome = service.claim_next_task(session, worker, settings)
        if outcome is None:
            session.rollback()
            return None
        task = outcome.task
        claimed = ClaimedTask(
            **task_out(task).model_dump(),
            lease_expiry=outcome.lease.lease_expiry,
            attempt=outcome.lease.attempt,
            granted_capabilities=outcome.granted,
            path_key=outcome.path_key,
            max_runtime_seconds=task.max_runtime_seconds or service.DEFAULT_MAX_RUNTIME_SECONDS,
            requires_review=bool(task.requires_review if task.requires_review is not None else 1),
        )
        session.commit()
        return claimed


@router.get("/v1/workers/next-task")
async def next_task(
    worker_id: str,
    wait: int = NEXT_TASK_WAIT_DEFAULT,
    ctx: WorkerContext = Depends(require_worker),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    """Long-poll claim: a ClaimedTask (200) or 204 once ``wait`` seconds pass.

    ``wait`` defaults to 20 s and is clamped to [0, 25]. Re-checks about once
    per second without blocking the event loop; every check uses a fresh
    short-lived session. Idle workers do not spin.
    """
    if worker_id != ctx.worker.id:
        raise forbidden("Worker id mismatch")
    # Release the auth session's connection before we start waiting.
    session.rollback()

    wait = max(0, min(wait, NEXT_TASK_WAIT_MAX))
    loop = asyncio.get_running_loop()
    deadline = loop.time() + wait
    while True:
        claimed = await run_in_threadpool(_claim_once, worker_id, settings)
        if claimed is not None:
            return Response(
                content=claimed.model_dump_json(),
                media_type="application/json",
                status_code=200,
            )
        remaining = deadline - loop.time()
        if remaining <= 0:
            return Response(status_code=204)
        await asyncio.sleep(min(NEXT_TASK_POLL_SECONDS, remaining))
