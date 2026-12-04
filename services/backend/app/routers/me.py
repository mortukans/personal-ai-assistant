"""The owner's data: export and delete-me (BUILD_SPEC §14).

Export never contains tokens, token hashes, device public keys, push tokens,
provider keys or project path keys. Delete revokes every credential, removes
every row and blob of the owner and answers 204; the app signs out locally.
"""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Response
from sqlmodel import Session, select

from ..audit import record_audit
from ..blobs import get_blob_store
from ..db import (
    Approval,
    Artifact,
    AssistantTurn,
    AudioClip,
    AuditEvent,
    Conversation,
    Device,
    DeviceSession,
    Integration,
    MemoryItem,
    Message,
    PairingCode,
    Project,
    ResultIdempotency,
    Task,
    TaskEvent,
    TaskLease,
    User,
    Worker,
    get_session,
)
from ..ids import iso
from ..schemas import MeExport, UserOut
from ..security import DeviceContext, require_device
from ..tasks import service
from ._common import caps, task_out
from .devices import public_key_fingerprint

router = APIRouter(tags=["auth"])


def _actor_ids(session: Session, user_id: str) -> set[str]:
    ids = {user_id}
    ids.update(session.exec(select(Device.id).where(Device.user_id == user_id)).all())
    ids.update(session.exec(select(Worker.id).where(Worker.user_id == user_id)).all())
    return ids


def build_export(session: Session, user: User) -> MeExport:
    devices = session.exec(select(Device).where(Device.user_id == user.id)).all()
    workers = session.exec(select(Worker).where(Worker.user_id == user.id)).all()
    projects = session.exec(select(Project).where(Project.owner_id == user.id)).all()
    tasks = session.exec(
        select(Task).where(Task.owner_id == user.id).order_by(Task.created_at)
    ).all()
    task_ids = [t.id for t in tasks]
    convs = session.exec(
        select(Conversation)
        .where(Conversation.user_id == user.id)
        .order_by(Conversation.created_at)
    ).all()
    approvals = (
        session.exec(
            select(Approval).where(Approval.task_id.in_(task_ids)).order_by(Approval.created_at)
        ).all()
        if task_ids else []
    )
    actors = _actor_ids(session, user.id)
    audits = session.exec(select(AuditEvent).order_by(AuditEvent.recorded_at)).all()

    return MeExport(
        exported_at=iso(),
        user=UserOut(id=user.id, created_at=user.created_at),
        devices=[
            {
                "id": d.id, "type": d.type, "name": d.name, "last_seen_at": d.last_seen_at,
                "revoked_at": d.revoked_at,
                "public_key_fingerprint": public_key_fingerprint(d.public_key),
                "push_registered": d.push_token is not None,
                "push_platform": d.push_platform,
            }
            for d in devices
        ],
        workers=[
            {
                "id": w.id, "name": w.name, "platform": w.platform,
                "capabilities": caps(w.capabilities), "last_heartbeat": w.last_heartbeat,
                "revoked_at": w.revoked_at, "paused": w.paused_at is not None,
            }
            for w in workers
        ],
        # path_key is the worker-local mapping key; it never leaves in an export.
        projects=[
            {"id": p.id, "display_name": p.display_name, "worker_id": p.worker_id}
            for p in projects
        ],
        tasks=[
            {
                **task_out(t).model_dump(),
                "granted_capabilities": caps(t.granted_capabilities),
                "result": service.latest_result(session, t.id),
                "events": service.get_events(session, t.id, 0),
                "artifacts": [
                    service.artifact_meta(a) for a in service.list_artifacts(session, t.id)
                ],
            }
            for t in tasks
        ],
        conversations=[
            {
                "id": c.id, "created_at": c.created_at, "last_message_at": c.last_message_at,
                "messages": [
                    {
                        "id": m.id, "role": m.role, "content": m.content,
                        "created_at": m.created_at, "provider": m.provider,
                    }
                    for m in session.exec(
                        select(Message)
                        .where(Message.conversation_id == c.id)
                        .order_by(Message.created_at)
                    ).all()
                ],
            }
            for c in convs
        ],
        approvals=[
            {
                "id": a.id, "task_id": a.task_id, "action_summary": a.action_summary,
                "risk_level": a.risk_level, "expires_at": a.expires_at,
                "decision": a.decision, "decided_at": a.decided_at, "decided_by": a.decided_by,
                "created_at": a.created_at,
            }
            for a in approvals
        ],
        audit_events=[
            {
                "id": e.id, "actor_id": e.actor_id, "action": e.action,
                "resource_id": e.resource_id, "outcome": e.outcome,
                "recorded_at": e.recorded_at,
                "detail": json.loads(e.detail) if e.detail else None,
            }
            for e in audits
            if e.actor_id in actors
        ],
    )


@router.get("/v1/me/export", response_model=MeExport)
def export_me(
    ctx: DeviceContext = Depends(require_device),
    session: Session = Depends(get_session),
) -> MeExport:
    record_audit(session, action="me.export", outcome="ok", actor_id=ctx.device.id,
                 resource_id=ctx.user.id)
    session.commit()
    return build_export(session, ctx.user)


def delete_owner(session: Session, user: User, *, actor_id: str) -> dict:
    """Remove every row and blob of the owner (no commit). Returns counts.

    Tokens and sessions are rows of the owner, so deleting them revokes every
    credential: a later request with an old token is a 401. Audit rows of the
    owner's actors are removed too; one final ``me.delete`` row (actor = the
    requesting device id) records that the deletion happened.
    """
    counts: dict[str, int] = {}

    def wipe(name: str, rows) -> None:
        rows = list(rows)
        for r in rows:
            session.delete(r)
        counts[name] = len(rows)

    def rows(model, *conditions):
        return session.exec(select(model).where(*conditions)).all()

    device_ids = list(session.exec(select(Device.id).where(Device.user_id == user.id)).all())
    task_ids = list(session.exec(select(Task.id).where(Task.owner_id == user.id)).all())
    conv_ids = list(
        session.exec(select(Conversation.id).where(Conversation.user_id == user.id)).all()
    )
    actors = _actor_ids(session, user.id)
    store = get_blob_store()

    # Blobs first (content-addressed: remove only when nothing else references them).
    artifact_rows = list(rows(Artifact, Artifact.task_id.in_(task_ids))) if task_ids else []
    owned_keys = {a.storage_key for a in artifact_rows}
    wipe("artifacts", artifact_rows)
    clip_rows = list(rows(AudioClip, AudioClip.device_id.in_(device_ids))) if device_ids else []
    owned_keys.update(c.storage_key for c in clip_rows)
    wipe("audio_clips", clip_rows)
    session.flush()
    blobs = 0
    for key in owned_keys:
        other = session.exec(
            select(Artifact.id).where(Artifact.storage_key == key).limit(1)
        ).first()
        other_clip = session.exec(
            select(AudioClip.id).where(AudioClip.storage_key == key).limit(1)
        ).first()
        if other is None and other_clip is None and store.delete(key):
            blobs += 1
    counts["blobs"] = blobs

    if task_ids:
        wipe("task_events", rows(TaskEvent, TaskEvent.task_id.in_(task_ids)))
        wipe("task_leases", rows(TaskLease, TaskLease.task_id.in_(task_ids)))
        wipe("approvals", rows(Approval, Approval.task_id.in_(task_ids)))
        wipe("result_idempotency", rows(ResultIdempotency, ResultIdempotency.task_id.in_(task_ids)))
    wipe("tasks", rows(Task, Task.owner_id == user.id))
    if conv_ids:
        wipe("messages", rows(Message, Message.conversation_id.in_(conv_ids)))
    wipe("assistant_turns", rows(AssistantTurn, AssistantTurn.user_id == user.id))
    wipe("conversations", rows(Conversation, Conversation.user_id == user.id))
    wipe("projects", rows(Project, Project.owner_id == user.id))
    wipe("workers", rows(Worker, Worker.user_id == user.id))
    if device_ids:
        wipe("device_sessions", rows(DeviceSession, DeviceSession.device_id.in_(device_ids)))
    wipe("devices", rows(Device, Device.user_id == user.id))
    wipe("pairing_codes", rows(PairingCode, PairingCode.user_id == user.id))
    wipe("integrations", rows(Integration, Integration.owner_id == user.id))
    wipe("memory_items", rows(MemoryItem, MemoryItem.owner_id == user.id))
    wipe("audit_events", [e for e in rows(AuditEvent) if e.actor_id in actors])
    session.delete(user)
    session.flush()
    record_audit(
        session, action="me.delete", outcome="ok", actor_id=actor_id, resource_id=user.id,
        detail={"rows": counts},
    )
    return counts


@router.delete("/v1/me", status_code=204)
def delete_me(
    ctx: DeviceContext = Depends(require_device),
    session: Session = Depends(get_session),
) -> Response:
    delete_owner(session, ctx.user, actor_id=ctx.device.id)
    session.commit()
    return Response(status_code=204)
