"""Authentication & authorization.

Two distinct Bearer scopes:
  * **device session** — issued to a paired iPhone/Watch. Short-lived access
    token + rotating refresh token. Identifies a user + device.
  * **worker token** — issued to a paired PC worker. Scope ``worker:*``. Workers
    make only outbound calls and never see other users' resources.

Tokens are opaque random strings (NOT JWTs). Only their SHA-256 hashes are
stored. Owner-scoping is enforced everywhere via ``require_owner``.
"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import Depends, Request
from sqlmodel import Session, select

from .audit import record_audit
from .db import Device, DeviceSession, User, Worker, get_session
from .errors import forbidden, unauthorized
from .ids import is_past, iso, iso_in, new_id, opaque_token, parse_iso, token_hash
from .ids import now as utcnow

# Persist device.last_seen_at at most this often per device (write throttle).
LAST_SEEN_THROTTLE_SECONDS = 60


def touch_last_seen(session: Session, device: Device) -> None:
    """Persist ``last_seen_at`` on an authenticated read, throttled per device.

    Commits immediately: read-only routes never commit, so without this the
    value would be lost. Nothing else is pending in the session at this point
    (dependencies run before the route body).
    """
    if device.last_seen_at:
        age = (utcnow() - parse_iso(device.last_seen_at)).total_seconds()
        if age < LAST_SEEN_THROTTLE_SECONDS:
            return
    device.last_seen_at = iso()
    session.add(device)
    session.commit()


def revoke_sessions_of_device(session: Session, device_id: str) -> int:
    """Revoke every session of a device, leaving the device row as is (no commit)."""
    count = 0
    for s in session.exec(
        select(DeviceSession).where(
            DeviceSession.device_id == device_id, DeviceSession.revoked_at.is_(None)
        )
    ).all():
        s.revoked_at = iso()
        session.add(s)
        count += 1
    return count


def revoke_device_sessions(session: Session, device: Device) -> None:
    """Mark a device and every session it holds as revoked (no commit)."""
    device.revoked_at = iso()
    session.add(device)
    revoke_sessions_of_device(session, device.id)


@dataclass
class DeviceContext:
    user: User
    device: Device
    session_row: DeviceSession


@dataclass
class WorkerContext:
    worker: Worker
    user_id: str


def _bearer(request: Request) -> str:
    header = request.headers.get("authorization") or request.headers.get("Authorization")
    if not header or not header.lower().startswith("bearer "):
        raise unauthorized("Missing bearer token")
    token = header.split(" ", 1)[1].strip()
    if not token:
        raise unauthorized("Empty bearer token")
    return token


# ---------------------------------------------------------------------------
# Token issuance / rotation
# ---------------------------------------------------------------------------

def issue_device_session(
    session: Session, device_id: str, *, access_ttl: int, refresh_ttl: int
) -> tuple[str, str, DeviceSession]:
    """Create a device session; returns (access_token, refresh_token, row).

    Raw tokens are returned to the caller exactly once; only hashes persist.
    """
    access = opaque_token()
    refresh = opaque_token()
    row = DeviceSession(
        id=new_id(),
        device_id=device_id,
        access_token_hash=token_hash(access),
        refresh_token_hash=token_hash(refresh),
        expires_at=iso_in(access_ttl),
        revoked_at=None,
        refresh_expires_at=iso_in(refresh_ttl),
        previous_refresh_hash=None,
    )
    session.add(row)
    return access, refresh, row


def rotate_device_session(
    session: Session, refresh_token: str, *, access_ttl: int, refresh_ttl: int
) -> tuple[str, str, DeviceSession]:
    """Rotate a session's tokens (BUILD_SPEC §14).

    * Expired refresh token -> 401 ``refresh token expired``.
    * Reuse: a token whose hash is the ``previous_refresh_hash`` of a session
      that already rotated means the token was presented twice (theft or a
      replay). Every session of that device is revoked, the event is audited as
      ``session.reuse_detected`` and the caller gets 401.
    * The refresh lifetime slides: each rotation re-issues it for ``refresh_ttl``.
    """
    rhash = token_hash(refresh_token)
    row = session.exec(
        select(DeviceSession).where(
            DeviceSession.refresh_token_hash == rhash,
            DeviceSession.revoked_at.is_(None),
        )
    ).first()
    if row is None:
        rotated = session.exec(
            select(DeviceSession).where(DeviceSession.previous_refresh_hash == rhash)
        ).first()
        if rotated is not None:
            revoked = revoke_sessions_of_device(session, rotated.device_id)
            record_audit(
                session, action="session.reuse_detected", outcome="deny",
                actor_id=rotated.device_id, resource_id=rotated.id,
                detail={"sessions_revoked": revoked},
            )
            session.commit()
            raise unauthorized("refresh token reuse detected")
        raise unauthorized("Invalid refresh token")
    if row.refresh_expires_at and is_past(row.refresh_expires_at):
        raise unauthorized("refresh token expired")
    access = opaque_token()
    refresh = opaque_token()
    row.previous_refresh_hash = row.refresh_token_hash
    row.access_token_hash = token_hash(access)
    row.refresh_token_hash = token_hash(refresh)
    row.expires_at = iso_in(access_ttl)
    row.refresh_expires_at = iso_in(refresh_ttl)
    session.add(row)
    return access, refresh, row


def issue_worker_token(session: Session, worker: Worker) -> str:
    token = opaque_token()
    worker.token_hash = token_hash(token)
    session.add(worker)
    return token


def rotate_worker_token(session: Session, worker: Worker, *, grace_seconds: int) -> str:
    """Issue a new worker token; the old one stays valid for ``grace_seconds``."""
    worker.previous_token_hash = worker.token_hash
    worker.previous_token_expires_at = iso_in(grace_seconds)
    return issue_worker_token(session, worker)


def worker_by_token_hash(session: Session, thash: str) -> Worker | None:
    """The worker holding this token: current, or previous within its grace window."""
    worker = session.exec(select(Worker).where(Worker.token_hash == thash)).first()
    if worker is not None:
        return worker
    worker = session.exec(select(Worker).where(Worker.previous_token_hash == thash)).first()
    if worker is None:
        return None
    if worker.previous_token_expires_at and not is_past(worker.previous_token_expires_at):
        return worker
    return None


# ---------------------------------------------------------------------------
# Dependencies
# ---------------------------------------------------------------------------

def require_device(
    request: Request, session: Session = Depends(get_session)
) -> DeviceContext:
    token = _bearer(request)
    thash = token_hash(token)
    sess = session.exec(
        select(DeviceSession).where(
            DeviceSession.access_token_hash == thash,
            DeviceSession.revoked_at.is_(None),
        )
    ).first()
    if sess is None:
        raise unauthorized("Unknown or revoked session")
    if is_past(sess.expires_at):
        raise unauthorized("Access token expired")
    device = session.get(Device, sess.device_id)
    if device is None or device.revoked_at is not None:
        raise unauthorized("Device revoked")
    user = session.get(User, device.user_id)
    if user is None:
        raise unauthorized("Unknown user")
    touch_last_seen(session, device)
    return DeviceContext(user=user, device=device, session_row=sess)


@dataclass
class Principal:
    """Either a device session or a worker — used by routes both may read."""

    user_id: str
    device: Device | None = None
    worker: Worker | None = None


def require_principal(
    request: Request, session: Session = Depends(get_session)
) -> Principal:
    """Accept a device-session OR a worker token.

    A worker legitimately reads the state of a task it is executing (e.g. to detect
    an externally-requested cancel). Owner-scoping is still enforced by the caller;
    this only establishes identity.
    """
    token = _bearer(request)
    thash = token_hash(token)
    sess = session.exec(
        select(DeviceSession).where(
            DeviceSession.access_token_hash == thash,
            DeviceSession.revoked_at.is_(None),
        )
    ).first()
    if sess is not None and not is_past(sess.expires_at):
        device = session.get(Device, sess.device_id)
        if device is not None and device.revoked_at is None:
            user = session.get(User, device.user_id)
            if user is not None:
                touch_last_seen(session, device)
                return Principal(user_id=user.id, device=device)
    worker = worker_by_token_hash(session, thash)
    if worker is not None and worker.revoked_at is None:
        return Principal(user_id=worker.user_id, worker=worker)
    raise unauthorized("Unknown or revoked credentials")


def require_worker(
    request: Request, session: Session = Depends(get_session)
) -> WorkerContext:
    token = _bearer(request)
    thash = token_hash(token)
    worker = worker_by_token_hash(session, thash)
    if worker is None:
        raise unauthorized("Unknown worker token")
    if worker.revoked_at is not None:
        # AUTH-03: a revoked worker is denied.
        raise unauthorized("Worker revoked")
    return WorkerContext(worker=worker, user_id=worker.user_id)


def require_owner(resource_owner_id: str | None, user: User) -> None:
    """Owner-scoping guard: cross-user access -> 403, no metadata leak."""
    if resource_owner_id != user.id:
        raise forbidden("You do not own this resource")
