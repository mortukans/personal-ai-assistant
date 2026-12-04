"""Auth: current user, device pairing, token refresh, and a dev bootstrap seam."""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends
from sqlmodel import Session, select

from ..audit import record_audit
from ..config import Settings, get_settings
from ..db import Device, PairingCode, User, Worker, get_session
from ..errors import conflict, not_found
from ..ids import is_past, iso, iso_in, new_id, normalize_code, pairing_code
from ..ratelimit import rate_limit
from ..schemas import (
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
    revoke_device_sessions,
    rotate_device_session,
)
from .devices import decode_public_key, device_out

router = APIRouter(tags=["auth"])


@router.get("/v1/me", response_model=Me)
def me(ctx: DeviceContext = Depends(require_device)) -> Me:
    return Me(
        user=UserOut(id=ctx.user.id, created_at=ctx.user.created_at),
        device=device_out(ctx.device),
    )


@router.post("/v1/auth/device/pair/start", response_model=PairStartOut)
def device_pair_start(
    ctx: DeviceContext = Depends(require_device),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> PairStartOut:
    """Owner-authenticated: an already-paired device starts pairing a new one."""
    code = pairing_code()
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


@router.post(
    "/v1/auth/device/pair/finish", response_model=TokenPair, dependencies=[Depends(rate_limit)]
)
def device_pair_finish(
    body: DevicePairFinish,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> TokenPair:
    """Complete pairing: consume the code, mint tokens for the new device.

    Codes are case-insensitive (generated lowercase; input stripped + lowercased).
    ``public_key`` must be a real P-256 key (base64 of the 65-byte X9.63 form,
    BUILD_SPEC §14); anything else is a 422 before the code is consumed. The
    key is identity evidence only: signatures are not verified yet.
    """
    decode_public_key(body.public_key)
    code = session.get(PairingCode, normalize_code(body.pairing_code))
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
        public_key=body.public_key.strip(),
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


@router.post(
    "/v1/auth/token/refresh", response_model=TokenPair, dependencies=[Depends(rate_limit)]
)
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
    pairing hardware. Disabled unless ENABLE_DEV_ROUTES=true.

    Idempotent on ``subject="dev"``: one user, one device, one worker. Every call
    mints fresh tokens; the previous device session is revoked and the worker
    token is rotated (the old credentials stop working).
    """
    user = session.exec(
        select(User).where(User.identity_provider == "local", User.subject == "dev")
    ).first()
    if user is None:
        user = User(id=new_id(), identity_provider="local", subject="dev", created_at=iso())
        session.add(user)

    device = session.exec(
        select(Device).where(
            Device.user_id == user.id, Device.name == "dev-iphone", Device.revoked_at.is_(None)
        )
    ).first()
    if device is None:
        device = Device(
            id=new_id(), user_id=user.id, type="iphone", name="dev-iphone",
            public_key="dev", last_seen_at=iso(),
        )
        session.add(device)
    else:
        # Revoke the previous session(s) but keep the device row.
        revoke_device_sessions(session, device)
        device.revoked_at = None
        session.add(device)
    access, refresh, _ = issue_device_session(
        session, device.id,
        access_ttl=settings.access_token_ttl, refresh_ttl=settings.refresh_token_ttl,
    )

    worker = session.exec(
        select(Worker).where(
            Worker.user_id == user.id, Worker.name == "dev-worker", Worker.revoked_at.is_(None)
        )
    ).first()
    if worker is None:
        worker = Worker(
            id=new_id(), user_id=user.id, name="dev-worker", platform="windows",
            capabilities=json.dumps(
                ["read_repo", "edit_branch", "run_tests", "git_commit", "git_push"]
            ),
            last_heartbeat=iso(),
        )
        session.add(worker)
    worker_token = issue_worker_token(session, worker)
    record_audit(session, action="dev.bootstrap", outcome="ok", actor_id=device.id)
    session.commit()
    return {
        "user_id": user.id,
        "device_id": device.id,
        "access_token": access,
        "refresh_token": refresh,
        "worker_id": worker.id,
        "worker_token": worker_token,
    }
