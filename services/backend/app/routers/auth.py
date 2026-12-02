"""Auth: current user, device pairing, token refresh, and a dev bootstrap seam."""

from __future__ import annotations

import json
import secrets

from fastapi import APIRouter, Depends
from sqlmodel import Session

from ..audit import record_audit
from ..config import Settings, get_settings
from ..db import Device, PairingCode, User, Worker, get_session
from ..errors import conflict, not_found
from ..ids import is_past, iso, iso_in, new_id
from ..schemas import (
    DeviceOut,
    DevicePairFinish,
    Me,
    PairStartOut,
    RefreshIn,
    TokenPair,
    UserOut,
)
from ..security import (
    DeviceContext,
    issue_device_session,
    issue_worker_token,
    require_device,
    rotate_device_session,
)

router = APIRouter(tags=["auth"])


@router.get("/v1/me", response_model=Me)
def me(ctx: DeviceContext = Depends(require_device)) -> Me:
    return Me(
        user=UserOut(id=ctx.user.id, created_at=ctx.user.created_at),
        device=DeviceOut(
            id=ctx.device.id,
            type=ctx.device.type,
            name=ctx.device.name,
            last_seen_at=ctx.device.last_seen_at,
            revoked_at=ctx.device.revoked_at,
        ),
    )


def _pairing_code() -> str:
    # Human-shaped short code for device pairing.
    return "-".join(secrets.token_hex(2) for _ in range(3))


@router.post("/v1/auth/device/pair/start", response_model=PairStartOut)
def device_pair_start(
    ctx: DeviceContext = Depends(require_device),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> PairStartOut:
    """Owner-authenticated: an already-paired device starts pairing a new one."""
    code = _pairing_code()
    row = PairingCode(
        code=code,
        user_id=ctx.user.id,
        kind="device",
        expires_at=iso_in(settings.pairing_ttl),
        consumed_at=None,
    )
    session.add(row)
    record_audit(session, action="device.pair.start", outcome="ok", actor_id=ctx.device.id)
    session.commit()
    return PairStartOut(pairing_code=code, expires_at=row.expires_at)


@router.post("/v1/auth/device/pair/finish", response_model=TokenPair)
def device_pair_finish(
    body: DevicePairFinish,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> TokenPair:
    """Complete pairing: consume the code, mint tokens for the new device."""
    code = session.get(PairingCode, body.pairing_code)
    if code is None or code.kind != "device":
        raise not_found("Unknown pairing code")
    # PAIR-01: reused or expired codes are rejected.
    if code.consumed_at is not None:
        raise conflict("Pairing code already used")
    if is_past(code.expires_at):
        raise conflict("Pairing code expired")

    device = Device(
        id=new_id(),
        user_id=code.user_id,
        type=body.device_type,
        name=body.device_name,
        public_key=body.public_key,
        last_seen_at=iso(),
        revoked_at=None,
    )
    session.add(device)
    code.consumed_at = iso()
    session.add(code)
    access, refresh, _ = issue_device_session(
        session, device.id,
        access_ttl=settings.access_token_ttl, refresh_ttl=settings.refresh_token_ttl,
    )
    record_audit(session, action="device.pair.finish", outcome="ok", actor_id=device.id)
    session.commit()
    return TokenPair(
        device_id=device.id,
        access_token=access,
        refresh_token=refresh,
        expires_in=settings.access_token_ttl,
    )


@router.post("/v1/auth/token/refresh", response_model=TokenPair)
def token_refresh(
    body: RefreshIn,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> TokenPair:
    access, refresh, row = rotate_device_session(
        session, body.refresh_token,
        access_ttl=settings.access_token_ttl, refresh_ttl=settings.refresh_token_ttl,
    )
    session.commit()
    return TokenPair(
        device_id=row.device_id,
        access_token=access,
        refresh_token=refresh,
        expires_in=settings.access_token_ttl,
    )


# ---------------------------------------------------------------------------
# DEV-ONLY routes (clearly marked; gated by ENABLE_DEV_ROUTES)
# ---------------------------------------------------------------------------

dev_router = APIRouter(tags=["auth"], prefix="/v1/auth/dev")


@dev_router.post("/bootstrap")
def dev_bootstrap(
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> dict:
    """DEV ONLY. Seed a user + paired device + session + paired worker, and
    return plaintext credentials so the whole loop is exercisable with no real
    pairing hardware. Disabled when ENABLE_DEV_ROUTES is false.
    """
    user = User(
        id=new_id(), identity_provider="local", subject="dev", created_at=iso()
    )
    session.add(user)
    device = Device(
        id=new_id(), user_id=user.id, type="iphone", name="dev-iphone",
        public_key="dev", last_seen_at=iso(),
    )
    session.add(device)
    access, refresh, _ = issue_device_session(
        session, device.id,
        access_ttl=settings.access_token_ttl, refresh_ttl=settings.refresh_token_ttl,
    )
    worker = Worker(
        id=new_id(), user_id=user.id, name="dev-worker", platform="windows",
        capabilities=json.dumps(
            ["read_repo", "edit_branch", "run_tests", "git_commit", "git_push"]
        ),
        last_heartbeat=iso(),
    )
    session.add(worker)
    worker_token = issue_worker_token(session, worker)
    session.commit()
    return {
        "user_id": user.id,
        "device_id": device.id,
        "access_token": access,
        "refresh_token": refresh,
        "worker_id": worker.id,
        "worker_token": worker_token,
    }
