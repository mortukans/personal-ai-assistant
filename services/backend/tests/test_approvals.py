"""APR-01 (stale hash), APR-02 (replayed nonce), and deny-on-expiry.

The lifecycle side of a decision (approved/rejected -> running, last_approval)
is covered in test_phase5.py (BUILD_SPEC §13)."""

from __future__ import annotations

from app.db import Approval
from app.tasks import service

from .conftest import Env, new_uuid


def _task_awaiting_approval(env: Env, creds: dict) -> str:
    """Drive a task to awaiting_approval with a fresh git_push approval."""
    body = {
        "client_request_id": new_uuid(),
        "task_type": "coding.request",
        "instruction": "commit and push the fix",
        "requested_capabilities": ["read_repo", "edit_branch", "git_push"],
    }
    tid = env.client.post("/v1/tasks", json=body, headers=Env.dev_headers(creds)).json()["id"]
    env.client.get(
        f"/v1/workers/next-task?worker_id={creds['worker_id']}",
        headers=Env.worker_headers(creds),
    )
    env.client.post(
        f"/v1/tasks/{tid}/events",
        json={"type": "task.started", "payload": {}},
        headers=Env.worker_headers(creds),
    )
    env.client.post(
        f"/v1/tasks/{tid}/events",
        json={
            "type": "task.awaiting_approval",
            "payload": {
                "action_summary": "git push origin ai/task-x-a1",
                "risk_level": "git_write",
                "capability": "git_push",
            },
        },
        headers=Env.worker_headers(creds),
    )
    return tid


def test_apr_02_replayed_nonce_rejected(env: Env):
    creds = env.bootstrap()
    tid = _task_awaiting_approval(env, creds)
    detail = env.client.get(f"/v1/tasks/{tid}", headers=Env.dev_headers(creds)).json()
    approval = detail["pending_approval"]
    assert approval is not None
    aid, nonce = approval["id"], approval["nonce"]

    first = env.client.post(
        f"/v1/approvals/{aid}/decision",
        json={"decision": "approved", "nonce": nonce},
        headers=Env.dev_headers(creds),
    )
    assert first.status_code == 200
    assert first.json()["decision"] == "approved"

    # APR-02: the single-use nonce cannot be replayed.
    replay = env.client.post(
        f"/v1/approvals/{aid}/decision",
        json={"decision": "approved", "nonce": nonce},
        headers=Env.dev_headers(creds),
    )
    assert replay.status_code == 409


def test_apr_01_stale_hash_rejected(env: Env):
    creds = env.bootstrap()
    tid = _task_awaiting_approval(env, creds)
    detail = env.client.get(f"/v1/tasks/{tid}", headers=Env.dev_headers(creds)).json()
    approval = detail["pending_approval"]
    aid, nonce = approval["id"], approval["nonce"]

    # Simulate the displayed command changing after hashing (stale action_hash).
    with env.session() as s:
        row = s.get(Approval, aid)
        row.action_hash = "deadbeef-stale-hash"
        s.add(row)
        s.commit()

    resp = env.client.post(
        f"/v1/approvals/{aid}/decision",
        json={"decision": "approved", "nonce": nonce},
        headers=Env.dev_headers(creds),
    )
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "conflict"


def test_approval_deny_on_expiry(env: Env):
    creds = env.bootstrap()
    tid = _task_awaiting_approval(env, creds)
    detail = env.client.get(f"/v1/tasks/{tid}", headers=Env.dev_headers(creds)).json()
    approval = detail["pending_approval"]
    aid, nonce = approval["id"], approval["nonce"]

    with env.session() as s:
        row = s.get(Approval, aid)
        row.expires_at = "2000-01-01T00:00:00.000Z"
        s.add(row)
        s.commit()

    resp = env.client.post(
        f"/v1/approvals/{aid}/decision",
        json={"decision": "approved", "nonce": nonce},
        headers=Env.dev_headers(creds),
    )
    assert resp.status_code == 409


def test_wrong_nonce_rejected(env: Env):
    creds = env.bootstrap()
    tid = _task_awaiting_approval(env, creds)
    aid = env.client.get(
        f"/v1/tasks/{tid}", headers=Env.dev_headers(creds)
    ).json()["pending_approval"]["id"]

    resp = env.client.post(
        f"/v1/approvals/{aid}/decision",
        json={"decision": "approved", "nonce": "not-the-real-nonce"},
        headers=Env.dev_headers(creds),
    )
    assert resp.status_code == 409


def test_git_push_requires_fresh_approval_not_implied(env: Env):
    """Policy: git_push is gated — submitting the task does not grant the push."""
    from app.policy import requires_fresh_approval

    assert requires_fresh_approval(["read_repo", "git_push"]) == ["git_push"]
    assert requires_fresh_approval(["read_repo", "edit_branch"]) == []
    # Unknown/destructive capabilities are never silently granted.
    assert service.grant_capabilities(["read_repo", "rm_rf_root"]) == ["read_repo"]
