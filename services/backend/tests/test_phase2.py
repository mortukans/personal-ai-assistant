"""Phase 2 — truthful, live state (BUILD_SPEC §10).

Finalization only via submit_result, recovery edges + 409 on illegal
transitions, scheduler backstops, SSE tail, approvals list, atomic claim and
project binding, create-time ownership, atomic event sequence, ClaimedTask
fields, long-poll, Idempotency-Key, dev-route gating, last_seen_at.
"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import timedelta

from fastapi.testclient import TestClient
from sqlmodel import select

from app.config import Settings, get_settings
from app.db import Approval, Artifact, Device, Task, TaskEvent, TaskLease, Worker
from app.ids import iso, new_id
from app.ids import now as utcnow
from app.main import create_app
from app.routers.tasks import sse_tail
from app.tasks import scheduler, service
from app.tasks import state_machine as sm

from .conftest import Env, _make_env, new_uuid, valid_public_key

# --- helpers ----------------------------------------------------------------

def _create(env: Env, creds: dict, **extra) -> dict:
    body = {
        "client_request_id": new_uuid(),
        "task_type": "coding.request",
        "instruction": "fix the failing tests",
        "requested_capabilities": ["read_repo", "edit_branch", "run_tests"],
    } | extra
    resp = env.client.post("/v1/tasks", json=body, headers=Env.dev_headers(creds))
    assert resp.status_code == 201, resp.text
    return resp.json()


def _claim(env: Env, creds: dict, *, wait: int = 0):
    return env.client.get(
        f"/v1/workers/next-task?worker_id={creds['worker_id']}&wait={wait}",
        headers=Env.worker_headers(creds),
    )


def _event(env: Env, creds: dict, tid: str, type_: str, payload: dict | None = None):
    return env.client.post(
        f"/v1/tasks/{tid}/events",
        json={"type": type_, "payload": payload or {}},
        headers=Env.worker_headers(creds),
    )


def _result_body(tid: str, status: str = "completed") -> dict:
    return {
        "task_id": tid, "status": status, "branch": f"ai/task-{tid}-a1",
        "summary": "done", "files_changed": ["a.py"], "review_required": True,
        "commit_created": False, "pushed": False,
    }


def _detail(env: Env, creds: dict, tid: str) -> dict:
    return env.client.get(f"/v1/tasks/{tid}", headers=Env.dev_headers(creds)).json()


# --- 1. finalization only via submit_result ----------------------------------

def test_terminal_worker_event_does_not_finalize(env: Env):
    creds = env.bootstrap()
    tid = _create(env, creds)["id"]
    assert _claim(env, creds).status_code == 200
    _event(env, creds, tid, "task.started")
    assert _event(env, creds, tid, "task.completed", {"summary": "self-report"}).status_code == 201

    detail = _detail(env, creds, tid)
    assert detail["state"] == "running"  # no false success
    assert detail["result"] is None
    # The event itself is stored (informational).
    evs = env.client.get(f"/v1/tasks/{tid}/events", headers=Env.dev_headers(creds)).json()
    assert evs[-1]["type"] == "task.completed"

    # Only the result finalizes.
    r = env.client.post(
        f"/v1/tasks/{tid}/result", json=_result_body(tid), headers=Env.worker_headers(creds)
    )
    assert r.status_code == 200
    assert r.json()["state"] == "completed"
    assert r.json()["result"]["summary"] == "done"


def test_failed_and_canceled_events_do_not_finalize(env: Env):
    creds = env.bootstrap()
    tid = _create(env, creds)["id"]
    _claim(env, creds)
    _event(env, creds, tid, "task.failed", {"error": "boom"})
    _event(env, creds, tid, "task.canceled")
    assert _detail(env, creds, tid)["state"] == "claimed"


# --- 2. state machine edges + 409 ----------------------------------------------

def test_new_transitions_allowed():
    assert sm.can_transition(sm.RUNNING, sm.QUEUED)
    assert sm.can_transition(sm.AWAITING_APPROVAL, sm.QUEUED)
    assert sm.can_transition(sm.CLAIMED, sm.AWAITING_APPROVAL)
    assert not sm.can_transition(sm.QUEUED, sm.COMPLETED)
    for t in ("task.completed", "task.failed", "task.canceled"):
        assert t not in sm.EVENT_STATE


def test_illegal_transition_is_409_envelope(env: Env):
    creds = env.bootstrap()
    tid = _create(env, creds)["id"]
    # Result for a task nobody claimed: queued -> completed is illegal.
    r = env.client.post(
        f"/v1/tasks/{tid}/result", json=_result_body(tid), headers=Env.worker_headers(creds)
    )
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "conflict"
    assert "queued -> completed" in r.json()["error"]["message"]
    assert _detail(env, creds, tid)["state"] == "queued"
    with env.session() as s:  # nothing was stored
        assert s.exec(select(Artifact).where(Artifact.task_id == tid)).all() == []


def test_awaiting_approval_from_claimed(env: Env):
    creds = env.bootstrap()
    tid = _create(env, creds, requested_capabilities=["read_repo", "git_push"])["id"]
    _claim(env, creds)
    _event(env, creds, tid, "task.awaiting_approval",
           {"action_summary": "git push", "capability": "git_push"})
    d = _detail(env, creds, tid)
    assert d["state"] == "awaiting_approval"
    assert d["pending_approval"] is not None


def _kill_worker_and_expire_lease(env: Env, creds: dict, tid: str) -> None:
    with env.session() as s:
        w = s.get(Worker, creds["worker_id"])
        w.last_heartbeat = None
        s.add(w)
        lease = s.get(TaskLease, tid)
        lease.lease_expiry = "2000-01-01T00:00:00.000Z"
        s.add(lease)
        s.commit()


def test_recovery_from_running(env: Env):
    creds = env.bootstrap()
    tid = _create(env, creds)["id"]
    _claim(env, creds)
    _event(env, creds, tid, "task.started")
    assert _detail(env, creds, tid)["state"] == "running"
    _kill_worker_and_expire_lease(env, creds, tid)

    report = scheduler.run_tick(get_settings())
    actions = {r["task_id"]: r["action"] for r in report["recovered"]}
    assert actions[tid] == "requeued"

    d = _detail(env, creds, tid)
    assert d["state"] == "queued"
    assert d["worker_id"] is None
    evs = env.client.get(f"/v1/tasks/{tid}/events", headers=Env.dev_headers(creds)).json()
    assert evs[-1]["type"] == "task.queued"
    assert evs[-1]["payload"] == {"recovered": True, "from_state": "running"}
    # Claimable again: attempt 2.
    claim = _claim(env, creds)
    assert claim.status_code == 200 and claim.json()["attempt"] == 2


# --- 3. scheduler --------------------------------------------------------------

def test_queued_ttl_expiry(env: Env):
    creds = env.bootstrap()
    old = _create(env, creds)["id"]
    fresh = _create(env, creds)["id"]
    with env.session() as s:
        t = s.get(Task, old)
        t.created_at = iso(utcnow() - timedelta(days=2))
        s.add(t)
        s.commit()

    report = scheduler.run_tick(get_settings())  # default TTL 86400
    assert report["expired_queued"] == [old]
    assert _detail(env, creds, old)["state"] == "expired"
    assert _detail(env, creds, fresh)["state"] == "queued"
    evs = env.client.get(f"/v1/tasks/{old}/events", headers=Env.dev_headers(creds)).json()
    assert evs[-1]["type"] == "task.expired"
    assert evs[-1]["payload"]["reason"] == "queued_ttl"


def test_max_runtime_backstop(env: Env):
    creds = env.bootstrap()
    tid = _create(env, creds, max_runtime_seconds=60)["id"]
    _claim(env, creds)
    _event(env, creds, tid, "task.started")
    # Within cap + grace: untouched.
    assert scheduler.run_tick(get_settings())["expired_runtime"] == []
    with env.session() as s:
        t = s.get(Task, tid)
        t.claimed_at = iso(utcnow() - timedelta(seconds=60 + 120 + 5))
        s.add(t)
        s.commit()
    report = scheduler.run_tick(get_settings())
    assert report["expired_runtime"] == [tid]
    assert _detail(env, creds, tid)["state"] == "expired"
    with env.session() as s:
        assert s.get(TaskLease, tid) is None
        ev = s.exec(select(TaskEvent).where(TaskEvent.task_id == tid).order_by(TaskEvent.seq)).all()
        assert ev[-1].kind == "task.expired"
        assert json.loads(ev[-1].payload_ref)["reason"] == "max_runtime"


def test_scheduler_settings_defaults():
    s = Settings()
    assert s.queued_ttl_seconds == 86400
    assert s.runtime_grace_seconds == 120
    assert scheduler.tick_interval(s) == s.lease_seconds / 2


def test_scheduler_loop_survives_exceptions(monkeypatch, env: Env):
    calls = {"n": 0}

    def boom(_settings):
        calls["n"] += 1
        raise RuntimeError("tick failed")

    monkeypatch.setattr(scheduler, "run_tick", boom)

    async def run():
        task = asyncio.create_task(scheduler.scheduler_loop(get_settings(), interval=0.01))
        await asyncio.sleep(0.2)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    asyncio.run(run())
    assert calls["n"] >= 2  # kept ticking after the first failure


# --- 4. SSE tail ---------------------------------------------------------------

def test_sse_tail_yields_new_events_then_closes_on_terminal(env: Env):
    creds = env.bootstrap()
    tid = _create(env, creds)["id"]

    async def run() -> tuple[list[str], list[str]]:
        gen = sse_tail(tid, 0, poll_seconds=0.02, heartbeat_seconds=0.01)
        first = [await anext(gen) for _ in range(3)]  # created, validated, queued
        # Idle: the next frame is a heartbeat comment, not an event.
        first.append(await anext(gen))

        # Append an event in another session AFTER the first read.
        with env.session() as s:
            service.emit_event(s, tid, "task.progress", {"note": "hi"})
            s.commit()
        later: list[str] = []
        while True:
            frame = await anext(gen)
            later.append(frame)
            if "event: task.progress" in frame:
                break

        # Terminal state closes the stream after its final event.
        with env.session() as s:
            service.cancel_task(s, s.get(Task, tid))
            s.commit()
        tail: list[str] = []
        async for frame in gen:
            tail.append(frame)
        return first + later, tail

    frames, tail = asyncio.run(run())
    assert frames[0].startswith("id: 1\nevent: task.created\ndata: ")
    assert json.loads(frames[0].split("data: ", 1)[1])["sequence"] == 1
    assert frames[3] == ": keepalive\n\n"  # heartbeat while idle
    assert any("id: 4\nevent: task.progress" in f for f in frames)
    assert [f for f in tail if f.startswith("id:")][-1].startswith("id: 5\nevent: task.canceled")


def test_sse_tail_stops_when_client_disconnects(env: Env):
    creds = env.bootstrap()
    tid = _create(env, creds)["id"]

    async def gone() -> bool:
        return True

    async def run() -> list[str]:
        return [f async for f in sse_tail(tid, 0, poll_seconds=0.01, is_disconnected=gone)]

    frames = asyncio.run(run())
    assert len(frames) == 3  # backlog sent, then closed on disconnect


# --- 5. approvals list ---------------------------------------------------------

def _awaiting(env: Env, creds: dict) -> str:
    tid = _create(env, creds, requested_capabilities=["read_repo", "git_push"])["id"]
    _claim(env, creds)
    _event(env, creds, tid, "task.awaiting_approval",
           {"action_summary": "git push ai/task to origin", "capability": "git_push"})
    return tid


def test_list_approvals_pending_decided_all(env: Env):
    creds = env.bootstrap()
    other = env.make_user("other")
    t1 = _awaiting(env, creds)
    t2 = _awaiting(env, creds)
    _awaiting(env, other)

    pending = env.client.get("/v1/approvals", headers=Env.dev_headers(creds)).json()
    assert {a["task_id"] for a in pending} == {t1, t2}  # owner-scoped
    assert all(a["decision"] is None for a in pending)

    # Decide t1; expire t2.
    a1 = next(a for a in pending if a["task_id"] == t1)
    r = env.client.post(f"/v1/approvals/{a1['id']}/decision",
                        json={"decision": "approved", "nonce": a1["nonce"]},
                        headers=Env.dev_headers(creds))
    assert r.status_code == 200
    with env.session() as s:
        a2 = s.exec(select(Approval).where(Approval.task_id == t2)).one()
        a2.expires_at = "2000-01-01T00:00:00.000Z"
        s.add(a2)
        s.commit()

    pending = env.client.get("/v1/approvals?status=pending", headers=Env.dev_headers(creds)).json()
    assert pending == []  # decided and expired are both excluded
    decided = env.client.get("/v1/approvals?status=decided", headers=Env.dev_headers(creds)).json()
    assert [a["task_id"] for a in decided] == [t1]
    everything = env.client.get("/v1/approvals?status=all", headers=Env.dev_headers(creds)).json()
    assert {a["task_id"] for a in everything} == {t1, t2}
    # Expired approval no longer shows as the task's pending approval.
    assert _detail(env, creds, t2)["pending_approval"] is None
    # Bad filter -> 422.
    bad = env.client.get("/v1/approvals?status=bogus", headers=Env.dev_headers(creds))
    assert bad.status_code == 422
    assert env.client.get("/v1/approvals").status_code == 401


# --- 6. claim correctness + create ownership -----------------------------------

def test_atomic_claim_skips_lost_race(env: Env, monkeypatch):
    creds = env.bootstrap()
    t1 = _create(env, creds)["id"]
    t2 = _create(env, creds)["id"]
    with env.session() as s:  # someone else wins t1 first
        assert service.atomic_claim(s, t1, "rival-worker") is True
        s.commit()
    # Force the candidate list to still include t1 (as a racing claimer sees it).
    monkeypatch.setattr(service, "queued_candidates", lambda _s, _w: [(t1, None), (t2, None)])
    with env.session() as s:
        w = s.get(Worker, creds["worker_id"])
        out = service.claim_next_task(s, w, get_settings())
        claimed_id = out.task.id if out is not None else None
        s.commit()
    assert claimed_id == t2
    with env.session() as s:
        assert s.get(Task, t1).worker_id == "rival-worker"
        assert service.atomic_claim(s, t1, creds["worker_id"]) is False


def test_project_bound_task_only_claimable_by_project_worker(env: Env):
    creds = env.bootstrap()
    project = env.client.post(
        "/v1/projects",
        json={"display_name": "demo", "worker_id": creds["worker_id"], "path_key": "demo"},
        headers=Env.dev_headers(creds),
    ).json()
    # A second worker of the SAME user.
    with env.session() as s:
        other = Worker(id=new_id(), user_id=creds["user_id"], name="pc-2", platform="linux",
                       capabilities="[]", token_hash="x")
        s.add(other)
        s.commit()
        other_id = other.id
    tid = _create(env, creds, project_id=project["id"])["id"]  # worker_id None
    settings = get_settings()
    with env.session() as s:
        assert service.claim_next_task(s, s.get(Worker, other_id), settings) is None
        out = service.claim_next_task(s, s.get(Worker, creds["worker_id"]), settings)
        assert out is not None and out.task.id == tid and out.path_key == "demo"


def test_create_rejects_foreign_project_and_worker(env: Env):
    creds = env.bootstrap()
    other = env.make_user("other")
    their_project = env.client.post(
        "/v1/projects",
        json={"display_name": "theirs", "worker_id": other["worker_id"], "path_key": "secret-path"},
        headers=Env.dev_headers(other),
    ).json()
    base = {"client_request_id": new_uuid(), "task_type": "coding.request", "instruction": "x"}
    r = env.client.post("/v1/tasks", json=base | {"project_id": their_project["id"]},
                        headers=Env.dev_headers(creds))
    assert r.status_code == 403 and "secret-path" not in r.text
    r = env.client.post("/v1/tasks", json=base | {"worker_id": other["worker_id"]},
                        headers=Env.dev_headers(creds))
    assert r.status_code == 403
    r = env.client.post("/v1/tasks", json=base | {"project_id": "nope"},
                        headers=Env.dev_headers(creds))
    assert r.status_code == 403
    with env.session() as s:
        assert s.exec(select(Task).where(Task.owner_id == creds["user_id"])).all() == []


def test_create_replay_with_different_payload_is_409(env: Env):
    creds = env.bootstrap()
    crid = new_uuid()
    body = {"client_request_id": crid, "task_type": "coding.request", "instruction": "one",
            "requested_capabilities": ["read_repo"]}
    first = env.client.post("/v1/tasks", json=body, headers=Env.dev_headers(creds))
    assert first.status_code == 201
    same = env.client.post("/v1/tasks", json=body, headers=Env.dev_headers(creds))
    assert same.status_code == 200
    diff = env.client.post("/v1/tasks", json=body | {"instruction": "two"},
                           headers=Env.dev_headers(creds))
    assert diff.status_code == 409
    assert diff.json()["error"]["code"] == "conflict"


# --- 7. atomic event sequence ----------------------------------------------------

def test_state_change_and_event_persist_together(env: Env):
    creds = env.bootstrap()
    tid = _create(env, creds)["id"]
    _claim(env, creds)
    assert _event(env, creds, tid, "task.started").status_code == 201
    with env.session() as s:
        t = s.get(Task, tid)
        evs = s.exec(
            select(TaskEvent).where(TaskEvent.task_id == tid).order_by(TaskEvent.seq)
        ).all()
        assert t.state == "running"
        assert [e.seq for e in evs] == [1, 2, 3, 4, 5]
        assert evs[-1].kind == "task.started"
        assert t.next_seq == 5  # allocator == last seq, no gaps, no retries

        # Two allocations in one transaction are consecutive and visible to the
        # ORM instance without any rollback.
        a = service.emit_event(s, tid, "task.progress", {"n": 1})
        b = service.emit_event(s, tid, "task.progress", {"n": 2})
        assert (a.seq, b.seq) == (6, 7)
        assert s.get(Task, tid).next_seq == 7
        s.rollback()
    with env.session() as s:
        assert s.get(Task, tid).next_seq == 5


# --- 8. ClaimedTask fields -------------------------------------------------------

def test_claimed_task_carries_runtime_cap_and_review_flag(env: Env):
    creds = env.bootstrap()
    _create(env, creds, max_runtime_seconds=300, requires_review=False)
    claim = _claim(env, creds)
    assert claim.status_code == 200
    body = claim.json()
    assert body["max_runtime_seconds"] == 300
    assert body["requires_review"] is False
    assert body["state"] == "claimed" and body["attempt"] == 1


# --- 9. long-poll ----------------------------------------------------------------

def test_next_task_returns_immediately_when_queued(env: Env):
    creds = env.bootstrap()
    tid = _create(env, creds)["id"]
    t0 = time.monotonic()
    r = _claim(env, creds, wait=20)
    assert r.status_code == 200 and r.json()["id"] == tid
    assert time.monotonic() - t0 < 2


def test_next_task_long_polls_then_204(env: Env):
    creds = env.bootstrap()
    t0 = time.monotonic()
    r = _claim(env, creds, wait=1)
    elapsed = time.monotonic() - t0
    assert r.status_code == 204
    assert 0.9 <= elapsed < 3


# --- 10. Idempotency-Key on result ------------------------------------------------

def test_result_idempotency_key(env: Env):
    creds = env.bootstrap()
    tid = _create(env, creds)["id"]
    _claim(env, creds)
    hdrs = Env.worker_headers(creds) | {"Idempotency-Key": "k-1"}
    first = env.client.post(f"/v1/tasks/{tid}/result", json=_result_body(tid), headers=hdrs)
    assert first.status_code == 200 and first.json()["state"] == "completed"
    again = env.client.post(f"/v1/tasks/{tid}/result", json=_result_body(tid), headers=hdrs)
    assert again.status_code == 200
    assert again.json() == first.json()
    # A late/duplicate result without the key for a terminal task stores nothing either.
    late = env.client.post(f"/v1/tasks/{tid}/result", json=_result_body(tid, "failed"),
                           headers=Env.worker_headers(creds))
    assert late.status_code == 200 and late.json()["state"] == "completed"
    with env.session() as s:
        arts = s.exec(select(Artifact).where(Artifact.task_id == tid)).all()
        assert len(arts) == 1


def test_result_idempotency_key_is_per_task(env: Env):
    creds = env.bootstrap()
    t1 = _create(env, creds)["id"]
    t2 = _create(env, creds)["id"]
    _claim(env, creds)
    _claim(env, creds)
    hdrs = Env.worker_headers(creds) | {"Idempotency-Key": "same-key"}
    r1 = env.client.post(f"/v1/tasks/{t1}/result", json=_result_body(t1), headers=hdrs)
    assert r1.status_code == 200
    r = env.client.post(f"/v1/tasks/{t2}/result", json=_result_body(t2), headers=hdrs)
    assert r.status_code == 200 and r.json()["state"] == "completed"


# --- 11. dev routes ---------------------------------------------------------------

def test_dev_routes_off_by_default(tmp_path, settings_env):
    settings_env(ENABLE_DEV_ROUTES="false")
    assert Settings(enable_dev_routes=False).enable_dev_routes is False
    assert get_settings().enable_dev_routes is False
    _make_env(tmp_path)
    with TestClient(create_app()) as client:
        assert client.post("/v1/auth/dev/bootstrap").status_code == 404
        assert client.get("/health").status_code == 200


def test_dev_bootstrap_is_idempotent(env: Env):
    first = env.bootstrap()
    second = env.bootstrap()
    assert (first["user_id"], first["device_id"], first["worker_id"]) == (
        second["user_id"], second["device_id"], second["worker_id"]
    )
    assert first["access_token"] != second["access_token"]
    assert first["worker_token"] != second["worker_token"]
    # Previous device session revoked, previous worker token rotated.
    assert env.client.get("/v1/me", headers=Env.dev_headers(first)).status_code == 401
    assert env.client.get("/v1/me", headers=Env.dev_headers(second)).status_code == 200
    assert _claim(env, first).status_code == 401
    assert _claim(env, second).status_code == 204
    with env.session() as s:
        assert len(s.exec(select(Worker)).all()) == 1
        assert len(s.exec(select(Device)).all()) == 1


# --- 12. pairing codes are case-insensitive ---------------------------------------

def test_pairing_code_case_insensitive(env: Env):
    creds = env.bootstrap()
    start = env.client.post("/v1/auth/device/pair/start", headers=Env.dev_headers(creds))
    code = start.json()["pairing_code"]
    assert code == code.lower() and len(code) == 14
    r = env.client.post("/v1/auth/device/pair/finish", json={
        "pairing_code": f"  {code.upper()} ", "device_type": "watch",
        "public_key": valid_public_key(), "device_name": "Watch",
    })
    assert r.status_code == 200, r.text
    me = env.client.get("/v1/me", headers={"Authorization": f"Bearer {r.json()['access_token']}"})
    assert me.status_code == 200


def test_worker_challenge_case_insensitive(env: Env):
    creds = env.bootstrap()
    start = env.client.post("/v1/workers/pair/start", headers=Env.dev_headers(creds))
    ch = start.json()["pairing_challenge"]
    assert ch == ch.lower()
    r = env.client.post("/v1/workers/pair/finish", json={
        "pairing_challenge": ch.upper(), "name": "pc", "platform": "windows", "capabilities": [],
    })
    assert r.status_code == 200, r.text


# --- 13. last_seen_at persisted on reads -------------------------------------------

def test_last_seen_at_persisted_and_throttled(env: Env):
    creds = env.bootstrap()
    stale = iso(utcnow() - timedelta(minutes=5))
    with env.session() as s:
        d = s.get(Device, creds["device_id"])
        d.last_seen_at = stale
        s.add(d)
        s.commit()
    assert env.client.get("/v1/me", headers=Env.dev_headers(creds)).status_code == 200
    with env.session() as s:
        seen = s.get(Device, creds["device_id"]).last_seen_at
    assert seen != stale and seen > stale

    recent = iso(utcnow() - timedelta(seconds=10))
    with env.session() as s:
        d = s.get(Device, creds["device_id"])
        d.last_seen_at = recent
        s.add(d)
        s.commit()
    env.client.get("/v1/tasks", headers=Env.dev_headers(creds))
    with env.session() as s:
        assert s.get(Device, creds["device_id"]).last_seen_at == recent  # throttled


# --- schema migration for pre-existing DBs -----------------------------------------

def test_init_db_migrates_old_tasks_table(tmp_path):
    from sqlalchemy import create_engine, text

    from app.db import init_db

    engine = create_engine(f"sqlite:///{(tmp_path / 'old.db').as_posix()}")
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE tasks (id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, project_id TEXT, "
            "worker_id TEXT, type TEXT NOT NULL, instruction TEXT, requested_capabilities TEXT, "
            "granted_capabilities TEXT, state TEXT NOT NULL, idempotency_key TEXT NOT NULL, "
            "max_runtime_seconds INTEGER, requires_review INTEGER, created_at TEXT NOT NULL, "
            "updated_at TEXT NOT NULL)"
        ))
        conn.execute(text(
            "CREATE TABLE task_events (id TEXT PRIMARY KEY, task_id TEXT NOT NULL, "
            "seq INTEGER NOT NULL, kind TEXT NOT NULL, payload_ref TEXT, created_at TEXT NOT NULL)"
        ))
        conn.execute(text(
            "INSERT INTO tasks (id, owner_id, type, state, idempotency_key, created_at, "
            "updated_at) VALUES ('t1', 'u', 'coding.request', 'queued', 'k', 'x', 'x')"
        ))
        for seq in (1, 2, 3):
            conn.execute(text(
                f"INSERT INTO task_events VALUES ('e{seq}', 't1', {seq}, 'task.created', "
                "'{}', 'x')"
            ))
    init_db(engine)
    with engine.begin() as conn:
        row = conn.execute(text("SELECT next_seq, claimed_at FROM tasks WHERE id='t1'")).one()
    assert tuple(row) == (3, None)
