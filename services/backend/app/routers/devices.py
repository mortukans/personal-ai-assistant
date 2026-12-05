"""Devices: list, revoke, and push-token registration (owner-scoped)."""

from __future__ import annotations

import base64
import binascii
import hashlib

from fastapi import APIRouter, Depends, Response
from sqlmodel import Session, select

from ..audit import record_audit
from ..db import Device, get_session
from ..errors import forbidden, not_found, validation
from ..ids import iso
from ..schemas import DeviceOut, PushTokenIn
from ..security import DeviceContext, require_device, revoke_device_sessions

router = APIRouter(tags=["devices"])

# X9.63 uncompressed P-256 point: 0x04 || X (32 bytes) || Y (32 bytes).
P256_UNCOMPRESSED_LEN = 65
P256_UNCOMPRESSED_PREFIX = 0x04
PUBLIC_KEY_HELP = (
    "public_key must be the base64 encoding of the 65-byte X9.63 (uncompressed, "
    "0x04-prefixed) P-256 public key, e.g. CryptoKit "
    "P256.Signing.PublicKey.x963Representation"
)


def decode_public_key(value: str) -> bytes:
    """Return the raw 65-byte key or raise 422 with a message that says why."""
    try:
        raw = base64.b64decode(value.strip(), validate=True)
    except (binascii.Error, ValueError):
        raise validation(f"{PUBLIC_KEY_HELP} (not valid base64)") from None
    if len(raw) != P256_UNCOMPRESSED_LEN:
        raise validation(f"{PUBLIC_KEY_HELP} (decoded to {len(raw)} bytes, expected 65)")
    if raw[0] != P256_UNCOMPRESSED_PREFIX:
        raise validation(f"{PUBLIC_KEY_HELP} (first byte is 0x{raw[0]:02x}, expected 0x04)")
    return raw


def public_key_fingerprint(value: str | None) -> str | None:
    """First 16 hex of sha256 over the raw key; None when the stored value is not a key."""
    if not value:
        return None
    try:
        raw = base64.b64decode(value.strip(), validate=True)
    except (binascii.Error, ValueError):
        return None
    if len(raw) != P256_UNCOMPRESSED_LEN or raw[0] != P256_UNCOMPRESSED_PREFIX:
        return None
    return hashlib.sha256(raw).hexdigest()[:16]


def device_out(d: Device) -> DeviceOut:
    return DeviceOut(
        id=d.id, type=d.type, name=d.name,
        last_seen_at=d.last_seen_at, revoked_at=d.revoked_at,
        public_key_fingerprint=public_key_fingerprint(d.public_key),
        push_registered=d.push_token is not None,
    )


@router.get("/v1/devices", response_model=list[DeviceOut])
def list_devices(
    ctx: DeviceContext = Depends(require_device),
    session: Session = Depends(get_session),
) -> list[DeviceOut]:
    rows = session.exec(select(Device).where(Device.user_id == ctx.user.id)).all()
    return [device_out(d) for d in rows]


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
    revoke_device_sessions(session, device)
    record_audit(
        session, action="device.revoke", outcome="ok",
        actor_id=ctx.device.id, resource_id=device_id,
    )
    session.commit()
    return Response(status_code=204)


# --- push token (PUSH-01) -----------------------------------------------------

def _own_device(device_id: str, ctx: DeviceContext, session: Session) -> Device:
    """Only the calling device may change its own push registration (else 403)."""
    device = session.get(Device, device_id)
    if device is None or device.user_id != ctx.user.id:
        raise not_found("Device not found")
    if device.id != ctx.device.id:
        raise forbidden("A device may only register its own push token")
    return device


@router.put("/v1/devices/{device_id}/push-token", status_code=204)
def put_push_token(
    device_id: str,
    body: PushTokenIn,
    ctx: DeviceContext = Depends(require_device),
    session: Session = Depends(get_session),
) -> Response:
    device = _own_device(device_id, ctx, session)
    device.push_token = body.token
    device.push_platform = body.platform
    device.push_environment = body.environment
    device.push_updated_at = iso()
    session.add(device)
    record_audit(
        session, action="device.push_token.set", outcome="ok",
        actor_id=ctx.device.id, resource_id=device.id,
        detail={"platform": body.platform, "environment": body.environment},
    )
    session.commit()
    return Response(status_code=204)


@router.delete("/v1/devices/{device_id}/push-token", status_code=204)
def delete_push_token(
    device_id: str,
    ctx: DeviceContext = Depends(require_device),
    session: Session = Depends(get_session),
) -> Response:
    device = _own_device(device_id, ctx, session)
    device.push_token = None
    device.push_platform = None
    device.push_environment = None
    device.push_updated_at = iso()
    session.add(device)
    record_audit(
        session, action="device.push_token.clear", outcome="ok",
        actor_id=ctx.device.id, resource_id=device.id,
    )
    session.commit()
    return Response(status_code=204)
