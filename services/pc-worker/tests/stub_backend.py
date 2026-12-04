"""In-process fake backend for the worker API, via httpx.MockTransport.

No real server, no network. Implements exactly the worker-facing endpoints the loop
uses, assigns monotonic event sequences, and dedupes result submissions by
``Idempotency-Key`` so retried submissions are provably idempotent.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

ARTIFACT_KINDS = {"diff", "log"}
ARTIFACT_MAX_BYTES = 5 * 1024 * 1024  # contract: 413 above the 5 MB cap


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
        # When set, EVERY result submit returns this status (e.g. 409 = already finalized).
        self.force_result_status: int | None = None
        # Artifacts: task_id -> [ArtifactMeta + "data" bytes]; content-addressed per task.
        self.artifacts: dict[str, list[dict[str, Any]]] = {}
        self.artifact_uploads: list[tuple[str, str, str]] = []  # (task_id, kind, name) seen
        self.fail_artifact_times: int = 0  # force N transient 503s on artifact upload
        self.fail_artifacts: bool = False  # every artifact upload returns 503
        # Approval loop (BUILD_SPEC §13): a task.awaiting_approval event creates the
        # approval (hash = sha256("<task_id>|<action_summary>")) and parks the task.
        self.approval_ttl_seconds: float = 300.0
        self.approvals: dict[str, dict[str, Any]] = {}  # approval id -> approval
        # Phase 6 (BUILD_SPEC §14): server kill switch, revocation, token rotation.
        self.paused: bool = False  # heartbeat -> {"ok": true, "paused": true}; next-task 204
        self.revoked: bool = False  # every worker-auth route -> 401
        # Token check: None = accept any bearer (legacy tests); otherwise the bearer must be
        # the current token or a previous one still inside its grace window.
        self.current_token: str | None = None
        self.previous_tokens: set[str] = set()
        self.rotations: list[str] = []  # worker ids that rotated
        self.unauthorized_hits: list[str] = []  # paths answered with 401

    # -- Phase 6 driving helpers --------------------------------------------

    def enforce_token(self, token: str = "worker-token") -> None:
        """Only ``token`` (plus rotated-out tokens in grace) is accepted from now on."""
        self.current_token = token

    def revoke(self) -> None:
        """``DELETE /v1/workers/{id}`` happened: the token is dead for every route."""
        self.revoked = True

    def expire_grace(self) -> None:
        """The rotation grace window elapsed: previous tokens stop working."""
        self.previous_tokens.clear()

    def _bearer(self, request: httpx.Request) -> str:
        auth = request.headers.get("Authorization", "")
        return auth[len("Bearer "):] if auth.startswith("Bearer ") else ""

    def _authorized(self, request: httpx.Request) -> bool:
        if self.revoked:
            return False
        if self.current_token is None:
            return True
        token = self._bearer(request)
        return token == self.current_token or token in self.previous_tokens

    def _unauthorized(self, path: str) -> httpx.Response:
        self.unauthorized_hits.append(path)
        return httpx.Response(
            401, json={"error": {"code": "unauthorized", "message": "invalid worker token"}}
        )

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

    def last_approval(self, task_id: str) -> dict[str, Any] | None:
        return self.tasks[task_id].get("last_approval")

    def decide(self, task_id: str, decision: str, *, device_id: str = "d-test") -> dict[str, Any]:
        """Record the human's decision; either way the task returns to ``running`` (§13)."""
        approval = self.tasks[task_id]["last_approval"]
        assert approval is not None, "no approval to decide"
        approval["decision"] = decision
        approval["decided_at"] = _now()
        approval["decided_by"] = device_id
        self.tasks[task_id]["state"] = "running"
        self._seq[task_id] = self._seq.get(task_id, 0) + 1
        self.events.setdefault(task_id, []).append({
            "event_id": f"e-{uuid.uuid4().hex[:8]}", "task_id": task_id,
            "sequence": self._seq[task_id], "type": "task.approval.decided",
            "occurred_at": _now(), "payload": {"decision": decision}, "visibility": "owner",
        })
        return approval

    def event_types(self, task_id: str) -> list[str]:
        return [e["type"] for e in self.events.get(task_id, [])]

    def events_of(self, task_id: str, event_type: str) -> list[dict[str, Any]]:
        return [e for e in self.events.get(task_id, []) if e["type"] == event_type]

    def artifact(self, task_id: str, artifact_id: str) -> dict[str, Any] | None:
        for meta in self.artifacts.get(task_id, []):
            if meta["id"] == artifact_id:
                return meta
        return None

    def artifacts_of_kind(self, task_id: str, kind: str) -> list[dict[str, Any]]:
        return [m for m in self.artifacts.get(task_id, []) if m["kind"] == kind]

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

        # Everything below is worker-authenticated (the pair route above is not).
        if not self._authorized(request):
            return self._unauthorized(path)

        if method == "POST" and path.endswith("/heartbeat"):
            self.heartbeats += 1
            if self.fail_heartbeats:
                return httpx.Response(503, json={"error": {"code": "down", "message": "no"}})
            return httpx.Response(200, json={"ok": True, "paused": self.paused})

        if method == "POST" and path.endswith("/token/rotate"):
            worker_id = path.split("/")[3]
            self.rotations.append(worker_id)
            new_token = "wtok-rotated-" + uuid.uuid4().hex
            old = self._bearer(request)
            if self.current_token is not None:
                self.previous_tokens.add(self.current_token)  # 60 s grace in the real backend
            elif old:
                self.previous_tokens.add(old)
            self.current_token = new_token
            return httpx.Response(200, json={"worker_id": worker_id, "worker_token": new_token})

        if method == "GET" and path == "/v1/workers/next-task":
            self.next_task_waits.append(request.url.params.get("wait"))
            if self.paused or not self.queue:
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
            if body["type"] == "task.awaiting_approval" and task_id in self.tasks:
                self._create_approval(task_id, body.get("payload", {}))
            return httpx.Response(201, json=event)

        if method == "POST" and path.endswith("/artifacts"):
            return self._upload_artifact(request)

        if method == "GET" and path.endswith("/artifacts"):
            task_id = path.split("/")[3]
            if task_id not in self.tasks:
                return httpx.Response(404, json={"error": {"code": "not_found", "message": "no"}})
            return httpx.Response(200, json=[self._meta(m) for m in self.artifacts.get(task_id, [])])

        if method == "GET" and "/artifacts/" in path:
            task_id, artifact_id = path.split("/")[3], path.split("/")[5]
            meta = self.artifact(task_id, artifact_id)
            if meta is None:
                return httpx.Response(404, json={"error": {"code": "not_found", "message": "no"}})
            ctype = "text/x-diff" if meta["kind"] == "diff" else "text/plain"
            return httpx.Response(200, content=meta["data"], headers={"Content-Type": ctype})

        if method == "POST" and path.endswith("/result"):
            task_id = path.split("/")[3]
            key = request.headers.get("Idempotency-Key", "")
            self.result_submissions.append(key)
            if task_id not in self.tasks:
                return httpx.Response(404, json={"error": {"code": "not_found", "message": "no"}})
            if self.force_result_status is not None:
                return httpx.Response(
                    self.force_result_status,
                    json={"error": {"code": "forced", "message": "forced by test"}},
                )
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

    def _upload_artifact(self, request: httpx.Request) -> httpx.Response:
        """``POST /v1/tasks/{id}/artifacts?kind=diff|log&name=…`` (raw body) -> ArtifactMeta."""
        task_id = request.url.path.split("/")[3]
        kind = request.url.params.get("kind", "")
        name = request.url.params.get("name") or ("patch.diff" if kind == "diff" else f"{kind}.txt")
        self.artifact_uploads.append((task_id, kind, name))
        if task_id not in self.tasks:
            return httpx.Response(404, json={"error": {"code": "not_found", "message": "no"}})
        if kind not in ARTIFACT_KINDS:
            return httpx.Response(
                422, json={"error": {"code": "validation", "message": f"bad kind {kind!r}"}}
            )
        if self.fail_artifacts or self.fail_artifact_times > 0:
            if self.fail_artifact_times > 0:
                self.fail_artifact_times -= 1
            return httpx.Response(503, json={"error": {"code": "again", "message": "retry"}})
        data = request.content or b""
        if len(data) > ARTIFACT_MAX_BYTES:
            return httpx.Response(413, json={"error": {"code": "too_large", "message": "5 MB cap"}})
        digest = hashlib.sha256(data).hexdigest()
        # Content-addressed: identical bytes (same kind/name) return the same artifact.
        for meta in self.artifacts.get(task_id, []):
            if meta["content_hash"] == digest and meta["kind"] == kind and meta["name"] == name:
                return httpx.Response(201, json=self._meta(meta))
        meta = {
            "id": str(uuid.uuid4()),
            "task_id": task_id,
            "kind": kind,
            "name": name,
            "size": len(data),
            "content_hash": digest,
            "created_at": _now(),
            "data": data,
        }
        self.artifacts.setdefault(task_id, []).append(meta)
        return httpx.Response(201, json=self._meta(meta))

    def _create_approval(self, task_id: str, payload: dict[str, Any]) -> None:
        summary = payload.get("action_summary") or f"High-risk action on task {task_id}"
        expires = datetime.now(UTC) + timedelta(seconds=self.approval_ttl_seconds)
        approval = {
            "id": f"a-{uuid.uuid4().hex[:8]}",
            "task_id": task_id,
            "action_summary": summary,
            "action_hash": hashlib.sha256(f"{task_id}|{summary}".encode()).hexdigest(),
            "risk_level": payload.get("risk_level") or "git_write",
            "expires_at": expires.isoformat().replace("+00:00", "Z"),
            "nonce": uuid.uuid4().hex,
            "decision": None,
            "decided_at": None,
            "decided_by": None,
        }
        self.approvals[approval["id"]] = approval
        task = self.tasks[task_id]
        task["last_approval"] = approval
        task["pending_approval"] = approval
        if task["state"] in {"claimed", "running"}:
            task["state"] = "awaiting_approval"

    # -- serializers ---------------------------------------------------------

    @staticmethod
    def _meta(meta: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in meta.items() if k != "data"}

    def _claimed(self, task_id: str) -> dict[str, Any]:
        t = self.tasks[task_id]
        return {k: v for k, v in t.items() if k not in {"pending_approval", "last_approval"}}

    def _detail(self, task_id: str) -> dict[str, Any]:
        t = self.tasks[task_id]
        pending = t.get("pending_approval")
        if pending is not None and pending.get("decision") is not None:
            pending = None  # decided approvals leave pending_approval (real backend behaviour)
        return {
            "id": t["id"],
            "state": t["state"],
            "latest_sequence": self._seq.get(task_id, 0),
            "branch": None,
            "pending_approval": pending,
            "last_approval": t.get("last_approval"),
            "artifacts": [self._meta(m) for m in self.artifacts.get(task_id, [])],
        }


def make_client(backend: FakeBackend, token: str = "worker-token") -> httpx.AsyncClient:
    transport = httpx.MockTransport(backend.handler)
    return httpx.AsyncClient(
        base_url="http://backend.test",
        transport=transport,
        headers={"Authorization": f"Bearer {token}"},
    )
