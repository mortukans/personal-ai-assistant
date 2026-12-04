"""AUTH-01/02/03 — authentication & owner-scoping invariants."""

from __future__ import annotations

from sqlmodel import select

from app.db import Worker
from app.ids import iso

from .conftest import Env, new_uuid


def _task_body() -> dict:
    return {
        "client_request_id": new_uuid(),
        "task_type": "assistant.query",
        "instruction": "hello",
        "requested_capabilities": [],
    }


def test_auth_01_unauth_task_rejected_no_queue_entry(env: Env):
    # No Authorization header.
    resp = env.client.post("/v1/tasks", json=_task_body())
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "unauthorized"

    # AUTH-01: no task/queue entry was created.
    from app.db import Task

    with env.session() as s:
        assert s.exec(select(Task)).all() == []


def test_auth_02_cross_user_read_forbidden_no_leak(env: Env):
    user_a = env.bootstrap()
    user_b = env.make_user("b")  # bootstrap is idempotent: a second user is inserted directly

    created = env.client.post(
        "/v1/tasks", json=_task_body() | {"instruction": "secret-b-instruction"},
        headers=Env.dev_headers(user_b),
    )
    assert created.status_code == 201
    task_id = created.json()["id"]

    # User A tries to read user B's task.
    resp = env.client.get(f"/v1/tasks/{task_id}", headers=Env.dev_headers(user_a))
    assert resp.status_code == 403
    body = resp.text
    # No metadata leak: B's instruction must not appear anywhere in the response.
    assert "secret-b-instruction" not in body


def test_auth_03_revoked_worker_claim_denied(env: Env):
    creds = env.bootstrap()
    # Revoke the worker directly (no self-service worker-revoke endpoint).
    with env.session() as s:
        worker = s.get(Worker, creds["worker_id"])
        worker.revoked_at = iso()
        s.add(worker)
        s.commit()

    resp = env.client.get(
        f"/v1/workers/next-task?worker_id={creds['worker_id']}",
        headers=Env.worker_headers(creds),
    )
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "unauthorized"
