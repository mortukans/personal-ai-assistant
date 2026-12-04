"""Provider selection and the ``notify_owner`` hook."""

from __future__ import annotations

from sqlmodel import Session, select

from ..config import get_settings
from ..db import Device
from ..ids import iso
from ..logging_config import get_logger, log_event
from .base import PushProvider, silent_payload
from .mock import MockPushProvider

log = get_logger("push")

_provider: PushProvider | None = None

# The task state changes that wake the apps (BUILD_SPEC §14).
NOTIFY_STATES = frozenset({"awaiting_approval", "completed", "failed", "canceled", "expired"})


def get_push_provider() -> PushProvider:
    global _provider
    if _provider is None:
        settings = get_settings()
        if settings.push_provider == "apns":
            from .apns import ApnsPushProvider  # lazy: optional extra `push`

            _provider = ApnsPushProvider(settings)
        else:
            _provider = MockPushProvider()
    return _provider


def set_push_provider(provider: PushProvider | None) -> None:
    """Test seam: swap the process-wide provider."""
    global _provider
    _provider = provider


def registered_devices(session: Session, user_id: str) -> list[Device]:
    return list(
        session.exec(
            select(Device).where(
                Device.user_id == user_id,
                Device.revoked_at.is_(None),
                Device.push_token.is_not(None),
            )
        ).all()
    )


def notify_owner(session: Session, user_id: str, reason: str) -> int:
    """Send one silent push to every registered device of the owner.

    Never raises. A provider answer that marks the token dead (410 /
    BadDeviceToken) clears the registration on the device row (added to the
    caller's session; the caller commits). Returns the number of sends attempted.
    """
    sent = 0
    try:
        provider = get_push_provider()
        for device in registered_devices(session, user_id):
            try:
                result = provider.send(
                    token=device.push_token or "",
                    platform=device.push_platform or "ios",
                    environment=device.push_environment or "sandbox",
                    payload=silent_payload(),
                )
            except Exception:  # noqa: BLE001 - a push failure never fails a task
                log.exception("push send failed (device %s)", device.id)
                continue
            sent += 1
            if result.clear_token:
                device.push_token = None
                device.push_platform = None
                device.push_environment = None
                device.push_updated_at = iso()
                session.add(device)
                log_event(
                    log, 20, "push.token.cleared", device_id=device.id,
                    status=result.status, reason=result.reason,
                )
        if sent:
            log_event(log, 20, "push.notify", reason=reason, sends=sent)
    except Exception:  # noqa: BLE001
        log.exception("notify_owner failed")
    return sent
