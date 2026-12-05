"""Push provider protocol."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


def silent_payload() -> dict:
    """The only payload ever sent: content-available, nothing else."""
    return {"aps": {"content-available": 1}}


@dataclass
class SendResult:
    ok: bool
    status: int | None = None
    reason: str | None = None
    # True when the provider says the token is dead (410 / BadDeviceToken): the
    # caller clears the stored registration.
    clear_token: bool = False


@runtime_checkable
class PushProvider(Protocol):
    name: str

    def send(
        self, *, token: str, platform: str, environment: str, payload: dict
    ) -> SendResult: ...
