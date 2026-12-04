"""In-process fake backend for the worker API, via httpx.MockTransport.

No real server, no network. Implements exactly the worker-facing endpoints the loop
uses, assigns monotonic event sequences, and dedupes result submissions by
``Idempotency-Key`` so retried submissions are provably idempotent.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

import httpx


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


class FakeBackend:
    def __init__(self) -> None:
        self.tasks: dict[str, dict[str, Any]] = {}
        self.queue: list[str] = []  # task_ids pending claim
        self.events: dict[str, list[dict[str, Any]]] = {}
        self.results: dict[str, dict[str, Any]] = {}
        self.result_submissions: list[str] = []  # idempotency keys seen (incl. duplicates)
        self.heartbeats: int = 0
        self.fail_heartbeats: bool = False  # make every heartbeat return 503
        self.next_task_waits: list[str | None] = []  # ?wait= values seen on next-task
        self.pair_challenge: str | None = None  # lowercase; None = accept any
        self.pair_requests: list[dict[str, Any]] = []
        self._seq: dict[str, int] = {}
        self.fail_result_times: int = 0  # force N transient 503s on result submit

    # -- driving helpers -----------------------------------------------------

    def add_task(self, **overrides: Any) -> str:
        task_id = overrides.pop("id", f"t-{uuid.uuid4().hex[:8]}")
        task = {
            "id": task_id,
            "task_type": "coding.request",
            "state": "claimed",
            "project_id": overrides.pop("project_id", "p-test"),
            "worker_id": overrides.pop("worker_id", "w-test"),
            "instruction": overrides.pop("instruction", "Do the thing."),
            "requested_capabilities": overrides.pop("requested_capabilities", []),
            "created_at": _now(),
            "updated_at": _now(),
            "lease_expiry": _now(),
            "attempt": overrides.pop("attempt", 1),
            "granted_capabilities": overrides.pop("granted_capabilities", []),
            "path_key": overrides.pop("path_key", "p-test"),
            "max_runtime_seconds": overrides.pop("max_runtime_seconds", 1800),
            "requires_review": overrides.pop("requires_review", True),
            "pending_approval": overrides.pop("pending_approval", None),
        }
        task.update(overrides)
        self.tasks[task_id] = task
        self.queue.append(task_id)
        self.events[task_id] = []
        return task_id

    def cancel_task(self, task_id: str) -> None:
        self.tasks[task_id]["state"] = "canceled"

    def set_state(self, task_id: str, state: str) -> None:
        self.tasks[task_id]["state"] = state

    def event_types(self, task_id: str) -> list[str]:
        return [e["type"] for e in self.events.get(task_id, [])]

    # -- transport handler ---------------------------------------------------

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method
        if method == "POST" and path == "/v1/workers/pair/finish":
            body = json.loads(request.content or b"{}")
            self.pair_requests.append(body)
            challenge = body.get("pairing_challenge", "")
            if self.pair_challenge is not None and challenge != self.pair_challenge:
                return httpx.Response(
                    404, json={"error": {"code": "not_found", "message": "unknown challenge"}}
                )
            return httpx.Response(
                200, json={"worker_id": "w-paired", "worker_token": "wtok-" + uuid.uuid4().hex}
            )

        if method == "POST" and path.endswith("/heartbeat"):
            self.heartbeats += 1
            if self.fail_heartbeats:
                return httpx.Response(503, json={"error": {"code": "down", "message": "no"}})
            return httpx.Response(200, json={"ok": True})

        if method == "GET" and path == "/v1/workers/next-task":
            self.next_task_waits.append(request.url.params.get("wait"))
            if not self.queue:
                return httpx.Response(204)
            task_id = self.queue.pop(0)
            return httpx.Response(200, json=self._claimed(task_id))

        if method == "GET" and path.startswith("/v1/tasks/") and path.count("/") == 3:
            task_id = path.split("/")[3]
            task = self.tasks.get(task_id)
            if task is None:
                return httpx.Response(404, json={"error": {"code": "not_found", "message": "no"}})
            return httpx.Response(200, json=self._detail(task_id))

        if method == "POST" and path.endswith("/events"):
            task_id = path.split("/")[3]
            body = json.loads(request.content or b"{}")
            self._seq[task_id] = self._seq.get(task_id, 0) + 1
            event = {
                "event_id": f"e-{uuid.uuid4().hex[:8]}",
                "task_id": task_id,
                "sequence": self._seq[task_id],
                "type": body["type"],
                "occurred_at": _now(),
                "payload": body.get("payload", {}),
                "visibility": "owner",
            }
            self.events.setdefault(task_id, []).append(event)
            return httpx.Response(201, json=event)

        if method == "POST" and path.endswith("/result"):
            task_id = path.split("/")[3]
            key = request.headers.get("Idempotency-Key", "")
            self.result_submissions.append(key)
            if self.fail_result_times > 0:
                self.fail_result_times -= 1
                return httpx.Response(503, json={"error": {"code": "again", "message": "retry"}})
            # Idempotent: only the first key wins; later duplicates return the stored result.
            if key not in self.results:
                self.results[key] = json.loads(request.content or b"{}")
                body = self.results[key]
                self.tasks[task_id]["state"] = body.get("status", "completed")
            return httpx.Response(200, json=self._detail(task_id))

        return httpx.Response(404, json={"error": {"code": "unknown", "message": path}})

    # -- serializers ---------------------------------------------------------

    def _claimed(self, task_id: str) -> dict[str, Any]:
        t = self.tasks[task_id]
        return {k: v for k, v in t.items() if k != "pending_approval"}

    def _detail(self, task_id: str) -> dict[str, Any]:
        t = self.tasks[task_id]
        return {
            "id": t["id"],
            "state": t["state"],
            "latest_sequence": self._seq.get(task_id, 0),
            "branch": None,
            "pending_approval": t.get("pending_approval"),
        }


def make_client(backend: FakeBackend, token: str = "worker-token") -> httpx.AsyncClient:
    transport = httpx.MockTransport(backend.handler)
    return httpx.AsyncClient(
        base_url="http://backend.test",
        transport=transport,
        headers={"Authorization": f"Bearer {token}"},
    )
