"""JOB-01..04 — idempotency, lease-expiry recovery, cancel, event reconnection."""

from __future__ import annotations

from sqlmodel import select

from app.config import get_settings
from app.db import Task, TaskLease, Worker
from app.ids import iso
from app.tasks import service
from app.tasks import state_machine as sm

from .conftest import Env, new_uuid


def _create_task(env: Env, creds: dict, *, caps=None, worker_id=None) -> dict:
    body = {
        "client_request_id": new_uuid(),
        "task_type": "coding.request",
        "instruction": "fix the failing tests",
        "requested_capabilities": caps or ["read_repo", "edit_branch", "run_tests"],
        "worker_id": worker_id,
    }
    resp = env.client.post("/v1/tasks", json=body, headers=Env.dev_headers(creds))
    assert resp.status_code == 201, resp.text
    return resp.json()


# --- JOB-01 -----------------------------------------------------------------

def test_job_01_idempotent_create(env: Env):
    creds = env.bootstrap()
    crid = new_uuid()
    body = {
        "client_request_id": crid,
        "task_type": "assistant.query",
        "instruction": "same request",
    }
    first = env.client.post("/v1/tasks", json=body, headers=Env.dev_headers(creds))
    second = env.client.post("/v1/tasks", json=body, headers=Env.dev_headers(creds))

    assert first.status_code == 201
    assert second.status_code == 200  # idempotent replay
    assert first.json()["id"] == second.json()["id"]

    with env.session() as s:
        tasks = s.exec(select(Task).where(Task.idempotency_key == crid)).all()
    assert len(tasks) == 1  # exactly one task / one queue entry


def test_job_01_replay_after_claim_returns_the_same_task(env: Env):
    """A client that lost the reply re-sends; the worker may have claimed the task meanwhile."""
    creds = env.bootstrap()
    body = {
        "client_request_id": new_uuid(),
        "task_type": "coding.request",
        "instruction": "fix the failing tests",
        "requested_capabilities": ["read_repo"],
    }
    first = env.client.post("/v1/tasks", json=body, headers=Env.dev_headers(creds))
    with env.session() as s:
        worker = s.get(Worker, creds["worker_id"])
        assert service.claim_next_task(s, worker, get_settings()) is not None
        s.commit()
    second = env.client.post("/v1/tasks", json=body, headers=Env.dev_headers(creds))
    assert second.status_code == 200, second.text
    assert second.json()["id"] == first.json()["id"]


# --- JOB-03 -----------------------------------------------------------------

def test_job_03_cancel_consistent_final_state(env: Env):
    creds = env.bootstrap()
    task = _create_task(env, creds)

    c1 = env.client.post(f"/v1/tasks/{task['id']}/cancel", headers=Env.dev_headers(creds))
    assert c1.status_code == 202

    detail = env.client.get(f"/v1/tasks/{task['id']}", headers=Env.dev_headers(creds)).json()
    assert detail["state"] == "canceled"

    # Cancel is idempotent and the state stays consistent.
    c2 = env.client.post(f"/v1/tasks/{task['id']}/cancel", headers=Env.dev_headers(creds))
    assert c2.status_code == 202
    detail2 = env.client.get(f"/v1/tasks/{task['id']}", headers=Env.dev_headers(creds)).json()
    assert detail2["state"] == "canceled"


# --- JOB-04 -----------------------------------------------------------------

def test_job_04_events_reconnect_after_cursor(env: Env):
    creds = env.bootstrap()
    task = _create_task(env, creds)
    tid = task["id"]

    # created, validated, queued => 3 events.
    evs = env.client.get(f"/v1/tasks/{tid}/events?after=0", headers=Env.dev_headers(creds)).json()
    assert [e["sequence"] for e in evs] == [1, 2, 3]
    assert [e["type"] for e in evs] == ["task.created", "task.validated", "task.queued"]

    # Worker claims (adds task.claimed => seq 4).
    claim = env.client.get(
        f"/v1/workers/next-task?worker_id={creds['worker_id']}",
        headers=Env.worker_headers(creds),
    )
    assert claim.status_code == 200

    after3 = env.client.get(
        f"/v1/tasks/{tid}/events?after=3", headers=Env.dev_headers(creds)
    ).json()
    assert [e["sequence"] for e in after3] == [4]
    assert after3[0]["type"] == "task.claimed"

    # Worker emits another event; reconnect after the last cursor loses nothing,
    # duplicates nothing.
    env.client.post(
        f"/v1/tasks/{tid}/events",
        json={"type": "task.analyzing", "payload": {"note": "reading repo"}},
        headers=Env.worker_headers(creds),
    )
    after4 = env.client.get(
        f"/v1/tasks/{tid}/events?after=4", headers=Env.dev_headers(creds)
    ).json()
    assert [e["sequence"] for e in after4] == [5]
    assert after4[0]["type"] == "task.analyzing"

    # SSE variant streams the same events (id: = sequence) and, since the stream
    # stays open until a terminal state, we cancel first so it closes.
    env.client.post(f"/v1/tasks/{tid}/cancel", headers=Env.dev_headers(creds))
    sse = env.client.get(
        f"/v1/tasks/{tid}/events?after=0",
        headers={**Env.dev_headers(creds), "Accept": "text/event-stream"},
    )
    assert sse.status_code == 200
    assert sse.headers["content-type"].startswith("text/event-stream")
    assert "id: 1\nevent: task.created\n" in sse.text
    assert "event: task.canceled\n" in sse.text


# --- JOB-02 -----------------------------------------------------------------

def _claim_via_service(env: Env, creds: dict, task_id: str) -> None:
    settings = get_settings()
    with env.session() as s:
        worker = s.get(Worker, creds["worker_id"])
        out = service.claim_next_task(s, worker, settings)
        assert out is not None and out.task.id == task_id
        s.commit()


def test_job_02_destructive_effect_not_duplicated(env: Env):
    """A git_push (destructive) task whose lease expired is NOT auto re-run."""
    creds = env.bootstrap()
    task = _create_task(env, creds, caps=["read_repo", "edit_branch", "git_push"])
    _claim_via_service(env, creds, task["id"])

    settings = get_settings()
    with env.session() as s:
        # Worker is dead: no recent heartbeat.
        worker = s.get(Worker, creds["worker_id"])
        worker.last_heartbeat = None
        s.add(worker)
        # Lease is expired.
        lease = s.get(TaskLease, task["id"])
        lease.lease_expiry = "2000-01-01T00:00:00.000Z"
        s.add(lease)
        s.commit()

    with env.session() as s:
        report = service.recover_stale_leases(s, settings, liveness_seconds=60)
        s.commit()

    actions = {r["task_id"]: r["action"] for r in report}
    assert actions[task["id"]] == "destructive_guard_failed"

    with env.session() as s:
        t = s.get(Task, task["id"])
        assert t.state == sm.FAILED  # guarded, not re-queued
        assert s.get(TaskLease, task["id"]) is None


def test_job_02_liveness_checked_before_recovery(env: Env):
    """If the worker is still alive, the task is NOT recovered/re-run."""
    creds = env.bootstrap()
    task = _create_task(env, creds)
    _claim_via_service(env, creds, task["id"])

    settings = get_settings()
    with env.session() as s:
        worker = s.get(Worker, creds["worker_id"])
        worker.last_heartbeat = iso()  # alive right now
        s.add(worker)
        lease = s.get(TaskLease, task["id"])
        lease.lease_expiry = "2000-01-01T00:00:00.000Z"  # expired
        s.add(lease)
        s.commit()

    with env.session() as s:
        report = service.recover_stale_leases(s, settings, liveness_seconds=600)
        s.commit()

    actions = {r["task_id"]: r["action"] for r in report}
    assert actions[task["id"]] == "worker_alive_skip"

    with env.session() as s:
        assert s.get(Task, task["id"]).state == sm.CLAIMED  # untouched


def test_job_02_safe_requeue_increments_attempt(env: Env):
    """A non-destructive task with a dead worker is safely re-queued; the next
    claim is attempt 2 (no duplicate execution, monotonic attempts)."""
    creds = env.bootstrap()
    task = _create_task(env, creds)
    _claim_via_service(env, creds, task["id"])

    settings = get_settings()
    with env.session() as s:
        worker = s.get(Worker, creds["worker_id"])
        worker.last_heartbeat = None  # dead
        s.add(worker)
        lease = s.get(TaskLease, task["id"])
        lease.lease_expiry = "2000-01-01T00:00:00.000Z"
        assert lease.attempt == 1
        s.add(lease)
        s.commit()

    with env.session() as s:
        report = service.recover_stale_leases(s, settings, liveness_seconds=60)
        s.commit()
    assert {r["task_id"]: r["action"] for r in report}[task["id"]] == "requeued"

    with env.session() as s:
        assert s.get(Task, task["id"]).state == sm.QUEUED

    # Re-claim: attempt advances to 2.
    settings = get_settings()
    with env.session() as s:
        worker = s.get(Worker, creds["worker_id"])
        out = service.claim_next_task(s, worker, settings)
        s.commit()
        assert out is not None
        assert out.lease.attempt == 2
