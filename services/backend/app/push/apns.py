"""APNs provider: HTTP/2 with provider-token (JWT ES256) authentication.

Needs the optional extra ``push`` (``httpx[http2]`` and ``PyJWT[crypto]``);
both are imported lazily so the default (mock) configuration has no new
dependencies. Settings: ``APNS_KEY_ID``, ``APNS_TEAM_ID``, ``APNS_KEY_P8`` (PEM
contents) or ``APNS_KEY_PATH``, ``APNS_TOPIC`` (the iOS bundle id; the watch app
is addressed with ``<bundle>.watchkitapp``). The host follows the device's
registered environment. Sends are silent background pushes (priority 5).
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from ..config import Settings
from ..logging_config import get_logger, log_event
from .base import SendResult

log = get_logger("push")

HOSTS = {
    "sandbox": "https://api.sandbox.push.apple.com",
    "production": "https://api.push.apple.com",
}
# Apple requires a fresh provider token at least every hour; refresh a bit earlier.
_JWT_MAX_AGE_SECONDS = 50 * 60
_DEAD_TOKEN_REASONS = {"BadDeviceToken", "Unregistered", "DeviceTokenNotForTopic"}


class ApnsPushProvider:
    name = "apns"

    def __init__(self, settings: Settings) -> None:
        self._key_id = settings.apns_key_id
        self._team_id = settings.apns_team_id
        self._topic = settings.apns_topic
        self._key_pem = settings.apns_key_p8 or ""
        if not self._key_pem and settings.apns_key_path:
            self._key_pem = Path(settings.apns_key_path).read_text(encoding="utf-8")
        missing = [
            n for n, v in (
                ("APNS_KEY_ID", self._key_id), ("APNS_TEAM_ID", self._team_id),
                ("APNS_TOPIC", self._topic), ("APNS_KEY_P8/APNS_KEY_PATH", self._key_pem),
            ) if not v
        ]
        if missing:
            raise RuntimeError(f"PUSH_PROVIDER=apns needs {', '.join(missing)}")
        self._jwt: str | None = None
        self._jwt_issued = 0.0
        self._lock = threading.Lock()
        self._client = None

    # -- auth ---------------------------------------------------------------

    def _provider_token(self) -> str:
        with self._lock:
            if self._jwt is None or time.time() - self._jwt_issued > _JWT_MAX_AGE_SECONDS:
                import jwt  # noqa: PLC0415  (PyJWT[crypto], optional extra `push`)

                self._jwt_issued = time.time()
                self._jwt = jwt.encode(
                    {"iss": self._team_id, "iat": int(self._jwt_issued)},
                    self._key_pem, algorithm="ES256", headers={"kid": self._key_id},
                )
            return self._jwt

    def _http(self):
        if self._client is None:
            import httpx  # noqa: PLC0415

            self._client = httpx.Client(http2=True, timeout=10.0)
        return self._client

    def topic_for(self, platform: str) -> str:
        return f"{self._topic}.watchkitapp" if platform == "watchos" else self._topic

    # -- send ----------------------------------------------------------------

    def send(
        self, *, token: str, platform: str, environment: str, payload: dict
    ) -> SendResult:
        host = HOSTS.get(environment, HOSTS["sandbox"])
        headers = {
            "authorization": f"bearer {self._provider_token()}",
            "apns-topic": self.topic_for(platform),
            "apns-push-type": "background",
            "apns-priority": "5",
        }
        resp = self._http().post(
            f"{host}/3/device/{token}", headers=headers, content=json.dumps(payload)
        )
        if resp.status_code == 200:
            return SendResult(ok=True, status=200)
        reason = None
        try:
            reason = resp.json().get("reason")
        except ValueError:
            pass
        dead = resp.status_code == 410 or reason in _DEAD_TOKEN_REASONS
        log_event(
            log, 30, "push.apns.rejected", status=resp.status_code, reason=reason,
            platform=platform, environment=environment, clear_token=dead,
        )
        return SendResult(ok=False, status=resp.status_code, reason=reason, clear_token=dead)
