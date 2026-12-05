"""Typed httpx client for the backend worker API.

Outbound only: the worker never accepts inbound connections. Transient failures are
retried with exponential backoff + jitter. Result submission is idempotent — the same
``Idempotency-Key`` is reused across retries so a network timeout can never record a
duplicate result (BUILD_SPEC §0, §4).
"""

from __future__ import annotations

import asyncio
import random
import uuid
from dataclasses import dataclass

import httpx

from worker.models import (
    ClaimedTask,
    CodingResult,
    TaskDetail,
    WorkerEvent,
)

_RETRYABLE_STATUS = {429, 500, 502, 503, 504}
ARTIFACT_KINDS = frozenset({"diff", "log"})


class BackendError(RuntimeError):
    def __init__(self, status: int, body: str) -> None:
        super().__init__(f"backend returned {status}: {body[:300]}")
        self.status = status
        self.body = body

    @property
    def unauthorized(self) -> bool:
        """The worker token was rejected (revoked, rotated past its grace, or wrong)."""
        return self.status == 401


@dataclass(frozen=True, slots=True)
class HeartbeatStatus:
    """``POST /v1/workers/{id}/heartbeat`` -> ``{"ok": true, "paused": bool}`` (BUILD_SPEC §14)."""

    ok: bool = True
    paused: bool = False


class BackendClient:
    def __init__(
        self,
        base_url: str,
        worker_token: str,
        *,
        poll_timeout_seconds: int = 25,
        max_retries: int = 4,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.poll_timeout_seconds = poll_timeout_seconds
        self.max_retries = max_retries
        headers = {
            "User-Agent": "pc-worker/0.1",
            "Accept": "application/json",
        }
        # Pairing runs before a token exists; the pair route is unauthenticated.
        if worker_token:
            headers["Authorization"] = f"Bearer {worker_token}"
        # A generous read timeout covers the long-poll; connect timeout stays short.
        timeout = httpx.Timeout(
            connect=10.0,
            read=poll_timeout_seconds + 15.0,
            write=30.0,
            pool=10.0,
        )
        self._client = client or httpx.AsyncClient(
            base_url=self.base_url, headers=headers, timeout=timeout
        )
        self._owns_client = client is None

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> BackendClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    # -- retry core ----------------------------------------------------------

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json: object | None = None,
        content: bytes | None = None,
        params: dict | None = None,
        headers: dict | None = None,
        retry: bool = True,
        expected: tuple[int, ...] = (200, 201, 202, 204),
    ) -> httpx.Response:
        attempt = 0
        while True:
            attempt += 1
            try:
                resp = await self._client.request(
                    method, path, json=json, content=content, params=params, headers=headers
                )
            except (httpx.TransportError, httpx.TimeoutException) as exc:
                if not retry or attempt > self.max_retries:
                    raise BackendError(0, f"transport error: {exc!r}") from exc
                await self._backoff(attempt)
                continue

            if resp.status_code in expected:
                return resp
            if retry and resp.status_code in _RETRYABLE_STATUS and attempt <= self.max_retries:
                await self._backoff(attempt)
                continue
            raise BackendError(resp.status_code, resp.text)

    async def _backoff(self, attempt: int) -> None:
        # Exponential backoff with full jitter, capped.
        delay = min(0.5 * (2 ** (attempt - 1)), 8.0)
        await asyncio.sleep(random.uniform(0, delay))

    # -- worker API ----------------------------------------------------------

    async def heartbeat(self, worker_id: str) -> HeartbeatStatus:
        """Heartbeat; the response carries the server kill switch (``paused``)."""
        resp = await self._request(
            "POST", f"/v1/workers/{worker_id}/heartbeat", expected=(200,)
        )
        data = resp.json() if resp.content else {}
        if not isinstance(data, dict):
            data = {}
        return HeartbeatStatus(ok=bool(data.get("ok", True)), paused=bool(data.get("paused", False)))

    async def rotate_token(self, worker_id: str) -> dict:
        """``POST /v1/workers/{id}/token/rotate`` -> ``{worker_id, worker_token}``.

        Authenticated with the CURRENT token; the backend keeps that one alive for a short
        grace period (``WORKER_TOKEN_GRACE_SECONDS``, default 60) so the caller can store
        the new one. Never retried: a retry after a lost response would rotate twice and
        the first new token would be gone.
        """
        resp = await self._request(
            "POST", f"/v1/workers/{worker_id}/token/rotate", retry=False, expected=(200,)
        )
        return resp.json()

    async def next_task(self, worker_id: str) -> ClaimedTask | None:
        """Long-poll claim. Returns a ClaimedTask (200) or None (204).

        ``wait`` asks the server to hold the request open for up to that many seconds
        (BUILD_SPEC §10: default 20, max 25) so an idle worker does not spin.
        """
        resp = await self._request(
            "GET",
            "/v1/workers/next-task",
            params={"worker_id": worker_id, "wait": int(self.poll_timeout_seconds)},
            expected=(200, 204),
        )
        if resp.status_code == 204 or not resp.content:
            return None
        return ClaimedTask.model_validate(resp.json())

    async def get_task(self, task_id: str) -> TaskDetail:
        resp = await self._request("GET", f"/v1/tasks/{task_id}", expected=(200,))
        return TaskDetail.model_validate(resp.json())

    async def post_event(self, task_id: str, event: WorkerEvent) -> dict:
        body = {"type": event.type.value, "payload": event.payload}
        resp = await self._request(
            "POST", f"/v1/tasks/{task_id}/events", json=body, expected=(201,)
        )
        return resp.json() if resp.content else {}

    async def submit_result(
        self,
        task_id: str,
        result: CodingResult,
        *,
        idempotency_key: str | None = None,
    ) -> TaskDetail:
        """Submit the verified result. Idempotent across retries."""
        key = idempotency_key or str(uuid.uuid4())
        resp = await self._request(
            "POST",
            f"/v1/tasks/{task_id}/result",
            json=result.model_dump(mode="json"),
            headers={"Idempotency-Key": key},
            expected=(200,),
        )
        return TaskDetail.model_validate(resp.json())

    async def upload_artifact(self, task_id: str, kind: str, name: str, data: bytes) -> dict:
        """``POST /v1/tasks/{id}/artifacts?kind=…&name=…`` with the raw bytes.

        Returns the ``ArtifactMeta`` dict (``id``, ``kind``, ``name``, ``size``, …).
        Retried like every other call; the backend is content-addressed, so a retry
        after a lost response yields the same artifact rather than a duplicate.
        """
        if kind not in ARTIFACT_KINDS:
            raise ValueError(f"artifact kind must be one of {sorted(ARTIFACT_KINDS)}; got {kind!r}")
        content_type = "text/x-diff" if kind == "diff" else "text/plain"
        resp = await self._request(
            "POST",
            f"/v1/tasks/{task_id}/artifacts",
            content=data,
            params={"kind": kind, "name": name},
            headers={"Content-Type": f"{content_type}; charset=utf-8"},
            expected=(200, 201),
        )
        return resp.json()

    # -- pairing helpers (operator-initiated) --------------------------------

    async def pair_finish(
        self, pairing_challenge: str, name: str, platform: str, capabilities: list[str]
    ) -> dict:
        """``POST /v1/workers/pair/finish`` -> ``{worker_id, worker_token}``.

        Challenges are case-insensitive (BUILD_SPEC §10); normalise before sending.
        """
        resp = await self._request(
            "POST",
            "/v1/workers/pair/finish",
            json={
                "pairing_challenge": pairing_challenge.strip().lower(),
                "name": name,
                "platform": platform,
                "capabilities": capabilities,
            },
            retry=False,
            expected=(200,),
        )
        return resp.json()
