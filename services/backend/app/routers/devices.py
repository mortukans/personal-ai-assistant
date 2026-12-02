"""Devices: list and revoke (owner-scoped)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Response
from sqlmodel import Session, select

from ..audit import record_audit
from ..db import Device, DeviceSession, get_session
from ..errors import not_found
from ..ids import iso
from ..schemas import DeviceOut
from ..security import DeviceContext, require_device

router = APIRouter(tags=["devices"])


@router.get("/v1/devices", response_model=list[DeviceOut])
def list_devices(
    ctx: DeviceContext = Depends(require_device),
    session: Session = Depends(get_session),
) -> list[DeviceOut]:
    rows = session.exec(select(Device).where(Device.user_id == ctx.user.id)).all()
    return [
        DeviceOut(
            id=d.id, type=d.type, name=d.name,
            last_seen_at=d.last_seen_at, revoked_at=d.revoked_at,
        )
        for d in rows
    ]


@router.delete("/v1/devices/{device_id}", status_code=204)
def revoke_device(
    device_id: str,
    ctx: DeviceContext = Depends(require_device),
    session: Session = Depends(get_session),
) -> Response:
    device = session.get(Device, device_id)
    # Owner-scoped: a device of another user is reported as not found (no leak).
    if device is None or device.user_id != ctx.user.id:
        raise not_found("Device not found")
    device.revoked_at = iso()
    session.add(device)
    for s in session.exec(
        select(DeviceSession).where(DeviceSession.device_id == device_id)
    ).all():
        s.revoked_at = iso()
        session.add(s)
    record_audit(
        session, action="device.revoke", outcome="ok",
        actor_id=ctx.device.id, resource_id=device_id,
    )
    session.commit()
    return Response(status_code=204)
