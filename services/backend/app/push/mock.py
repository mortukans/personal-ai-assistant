"""Mock push provider: records every send in memory and logs at INFO."""

from __future__ import annotations

from dataclasses import dataclass, field

from ..logging_config import get_logger, log_event
from .base import SendResult

log = get_logger("push")


@dataclass
class RecordedSend:
    token: str
    platform: str
    environment: str
    payload: dict


@dataclass
class MockPushProvider:
    name: str = "mock"
    sends: list[RecordedSend] = field(default_factory=list)
    # Tokens the "provider" reports as dead (simulates APNs 410 Unregistered /
    # 400 BadDeviceToken).
    dead_tokens: set[str] = field(default_factory=set)
    # Make send() blow up, to prove notify_owner never raises.
    raise_on_send: bool = False

    def send(
        self, *, token: str, platform: str, environment: str, payload: dict
    ) -> SendResult:
        if self.raise_on_send:
            raise RuntimeError("mock push transport failure")
        self.sends.append(RecordedSend(token, platform, environment, payload))
        log_event(
            log, 20, "push.send", provider="mock", platform=platform, environment=environment
        )
        if token in self.dead_tokens:
            return SendResult(ok=False, status=410, reason="Unregistered", clear_token=True)
        return SendResult(ok=True, status=200)
