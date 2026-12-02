"""Workers: list, pairing, heartbeat, and the long-poll claim of the next task."""

from __future__ import annotations

import json
import secrets

from fastapi import APIRouter, Depends, Response
from sqlmodel import Session, select

from ..audit import record_audit
from ..config import Settings, get_settings
from ..db import PairingCode, Worker, get_session
from ..errors import conflict, forbidden, not_found
from ..ids import is_past, iso, iso_in, new_id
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
    challenge = secrets.token_urlsafe(24)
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
    code = session.get(PairingCode, body.pairing_challenge)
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


@router.get("/v1/workers/next-task")
def next_task(
    worker_id: str,
    ctx: WorkerContext = Depends(require_worker),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    """Long-poll claim. Returns a ClaimedTask (200) or 204 when none is queued.

    (Single-shot claim; the worker re-polls. A production build would hold the
    connection open; the lease semantics are identical.)
    """
    if worker_id != ctx.worker.id:
        raise forbidden("Worker id mismatch")
    outcome = service.claim_next_task(session, ctx.worker, settings)
    if outcome is None:
        session.commit()
        return Response(status_code=204)
    base = task_out(outcome.task).model_dump()
    claimed = ClaimedTask(
        **base,
        lease_expiry=outcome.lease.lease_expiry,
        attempt=outcome.lease.attempt,
        granted_capabilities=outcome.granted,
        path_key=outcome.path_key,
    )
    session.commit()
    return Response(
        content=claimed.model_dump_json(),
        media_type="application/json",
        status_code=200,
    )
