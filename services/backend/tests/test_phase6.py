"""Phase 6 — hardening (BUILD_SPEC §14): sessions, worker lifecycle, rate limits,
device keys, audio limits/retention, silent push, list bounds, export/delete."""

from __future__ import annotations

import base64
import json

from sqlmodel import select

from app.audio_retention import purge_audio_clips
from app.blobs import get_blob_store
from app.config import get_settings
from app.db import (
    Artifact,
    AudioClip,
    AuditEvent,
    Device,
    DeviceSession,
    Task,
    TaskLease,
    User,
    Worker,
)
from app.ids import iso, token_hash
from app.push import MockPushProvider, set_push_provider
from app.tasks import scheduler
from app.tasks import state_machine as sm

from .conftest import Env, new_uuid, valid_public_key

H = Env.dev_headers
W = Env.worker_headers


def _refresh(env: Env, token: str):
    return env.client.post("/v1/auth/token/refresh", json={"refresh_token": token})


def _bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _coding_task(env: Env, creds: dict, **extra) -> dict:
    body = {
        "client_request_id": new_uuid(),
        "task_type": "coding.request",
        "instruction": "fix the failing tests",
        "requested_capabilities": ["read_repo", "edit_branch", "run_tests"],
        "worker_id": creds["worker_id"],
    } | extra
    resp = env.client.post("/v1/tasks", json=body, headers=H(creds))
    assert resp.status_code == 201, resp.text
    return resp.json()


def _claim(env: Env, creds: dict) -> dict:
    resp = env.client.get(
        f"/v1/workers/next-task?worker_id={creds['worker_id']}&wait=0", headers=W(creds)
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _pair_device(env: Env, creds: dict, *, name: str = "Watch", key: str | None = None) -> dict:
    start = env.client.post("/v1/auth/device/pair/start", headers=H(creds))
    assert start.status_code == 200
    finish = env.client.post(
        "/v1/auth/device/pair/finish",
        json={
            "pairing_code": start.json()["pairing_code"], "device_type": "watch",
            "public_key": key or valid_public_key(), "device_name": name,
        },
    )
    assert finish.status_code == 200, finish.text
    return finish.json()


# ---------------------------------------------------------------------------
# 1. Sessions: refresh lifetime + reuse detection
# ---------------------------------------------------------------------------

def test_refresh_sets_lifetime_and_rotates_previous_hash(env: Env):
    creds = env.bootstrap()
    with env.session() as s:
        row = s.exec(select(DeviceSession).where(
            DeviceSession.refresh_token_hash == token_hash(creds["refresh_token"]))).one()
        assert row.refresh_expires_at and row.previous_refresh_hash is None
    rotated = _refresh(env, creds["refresh_token"])
    assert rotated.status_code == 200
    with env.session() as s:
        row = s.exec(select(DeviceSession).where(
            DeviceSession.device_id == creds["device_id"],
            DeviceSession.revoked_at.is_(None),
        )).one()
        assert row.previous_refresh_hash == token_hash(creds["refresh_token"])
        assert row.refresh_token_hash == token_hash(rotated.json()["refresh_token"])


def test_expired_refresh_token_is_401(env: Env):
    creds = env.bootstrap()
    with env.session() as s:
        row = s.exec(select(DeviceSession).where(
            DeviceSession.refresh_token_hash == token_hash(creds["refresh_token"]))).one()
        row.refresh_expires_at = "2000-01-01T00:00:00.000Z"
        s.add(row)
        s.commit()
    resp = _refresh(env, creds["refresh_token"])
    assert resp.status_code == 401
    assert resp.json()["error"]["message"] == "refresh token expired"


def test_refresh_reuse_revokes_every_session_of_the_device(env: Env):
    creds = env.bootstrap()
    first = _refresh(env, creds["refresh_token"])
    assert first.status_code == 200
    new_access = first.json()["access_token"]
    assert env.client.get("/v1/me", headers=_bearer(new_access)).status_code == 200

    # The OLD refresh token is presented again (theft / replay).
    reuse = _refresh(env, creds["refresh_token"])
    assert reuse.status_code == 401
    assert reuse.json()["error"]["message"] == "refresh token reuse detected"

    # Every session of the device is dead: the legitimately rotated one too.
    assert env.client.get("/v1/me", headers=_bearer(new_access)).status_code == 401
    assert _refresh(env, first.json()["refresh_token"]).status_code == 401
    with env.session() as s:
        sessions = s.exec(select(DeviceSession).where(
            DeviceSession.device_id == creds["device_id"])).all()
        assert sessions and all(x.revoked_at for x in sessions)
        audit = s.exec(
            select(AuditEvent).where(AuditEvent.action == "session.reuse_detected")
        ).all()
        assert len(audit) == 1 and audit[0].actor_id == creds["device_id"]
        # The device itself stays paired (no revoked_at): it re-pairs with a code.
        assert s.get(Device, creds["device_id"]).revoked_at is None


# ---------------------------------------------------------------------------
# 2. Worker lifecycle: rotate, revoke, pause/resume
# ---------------------------------------------------------------------------

def test_worker_token_rotate_with_grace_window(env: Env):
    creds = env.bootstrap()
    wid = creds["worker_id"]
    rot = env.client.post(f"/v1/workers/{wid}/token/rotate", headers=W(creds))
    assert rot.status_code == 200
    body = rot.json()
    assert body["worker_id"] == wid and body["worker_token"] != creds["worker_token"]
    new = {"worker_id": wid, "worker_token": body["worker_token"]}

    # Both tokens work during the grace window.
    assert env.client.post(f"/v1/workers/{wid}/heartbeat", headers=W(new)).status_code == 200
    assert env.client.post(f"/v1/workers/{wid}/heartbeat", headers=W(creds)).status_code == 200
    with env.session() as s:
        w = s.get(Worker, wid)
        assert w.previous_token_hash == token_hash(creds["worker_token"])
        assert w.previous_token_expires_at
        w.previous_token_expires_at = "2000-01-01T00:00:00.000Z"
        s.add(w)
        s.commit()
    # Grace over: the old token is dead, the new one lives.
    assert env.client.post(f"/v1/workers/{wid}/heartbeat", headers=W(creds)).status_code == 401
    assert env.client.post(f"/v1/workers/{wid}/heartbeat", headers=W(new)).status_code == 200
    with env.session() as s:
        assert s.exec(select(AuditEvent).where(AuditEvent.action == "worker.token.rotate")).first()


def test_worker_token_rotate_only_own_id(env: Env):
    creds = env.bootstrap()
    other = env.make_user("o")
    resp = env.client.post(f"/v1/workers/{other['worker_id']}/token/rotate", headers=W(creds))
    assert resp.status_code == 403
    # A device token cannot rotate a worker token.
    resp = env.client.post(f"/v1/workers/{creds['worker_id']}/token/rotate", headers=H(creds))
    assert resp.status_code == 401


def test_delete_worker_revokes_token_and_recovery_requeues_its_task(env: Env):
    creds = env.bootstrap()
    wid = creds["worker_id"]
    task = _coding_task(env, creds)
    _claim(env, creds)
    env.client.post(f"/v1/tasks/{task['id']}/events", json={"type": "task.started"},
                    headers=W(creds))
    assert env.client.post(f"/v1/workers/{wid}/heartbeat", headers=W(creds)).status_code == 200

    gone = env.client.delete(f"/v1/workers/{wid}", headers=H(creds))
    assert gone.status_code == 204
    # Token rejected from now on (heartbeat and next-task), even with a fresh heartbeat before.
    assert env.client.post(f"/v1/workers/{wid}/heartbeat", headers=W(creds)).status_code == 401
    nt = env.client.get(f"/v1/workers/next-task?worker_id={wid}&wait=0", headers=W(creds))
    assert nt.status_code == 401
    listed = env.client.get("/v1/workers", headers=H(creds)).json()
    assert [w["revoked_at"] is not None for w in listed if w["id"] == wid] == [True]

    # The existing stale-lease recovery returns the running task to queued.
    report = scheduler.run_tick(get_settings())
    assert {r["task_id"]: r["action"] for r in report["recovered"]}[task["id"]] == "requeued"
    with env.session() as s:
        t = s.get(Task, task["id"])
        assert t.state == sm.QUEUED and t.worker_id is None
    # Idempotent; unknown / foreign ids are 404 without a leak.
    assert env.client.delete(f"/v1/workers/{wid}", headers=H(creds)).status_code == 204
    assert env.client.delete("/v1/workers/nope", headers=H(creds)).status_code == 404
    other = env.make_user("o")
    foreign = env.client.delete(f"/v1/workers/{other['worker_id']}", headers=H(creds))
    assert foreign.status_code == 404
    with env.session() as s:
        assert s.get(Worker, other["worker_id"]).revoked_at is None


def test_delete_worker_keeps_destructive_guard(env: Env):
    """A revoked worker's git_push task is failed for a human, never re-run."""
    creds = env.bootstrap()
    task = _coding_task(env, creds, requested_capabilities=["read_repo", "edit_branch", "git_push"])
    _claim(env, creds)
    gone = env.client.delete(f"/v1/workers/{creds['worker_id']}", headers=H(creds))
    assert gone.status_code == 204
    report = scheduler.run_tick(get_settings())
    actions = {r["task_id"]: r["action"] for r in report["recovered"]}
    assert actions[task["id"]] == "destructive_guard_failed"
    with env.session() as s:
        assert s.get(Task, task["id"]).state == sm.FAILED


def test_pause_and_resume_worker(env: Env):
    creds = env.bootstrap()
    wid = creds["worker_id"]
    task = _coding_task(env, creds)

    paused = env.client.post(f"/v1/workers/{wid}/pause", headers=H(creds))
    assert paused.status_code == 200 and paused.json()["paused"] is True
    hb = env.client.post(f"/v1/workers/{wid}/heartbeat", headers=W(creds))
    assert hb.json() == {"ok": True, "paused": True}
    nt = env.client.get(f"/v1/workers/next-task?worker_id={wid}&wait=0", headers=W(creds))
    assert nt.status_code == 204  # queued task exists, but the kill switch is on
    assert [w["paused"] for w in env.client.get("/v1/workers", headers=H(creds)).json()
            if w["id"] == wid] == [True]
    with env.session() as s:
        assert s.get(Task, task["id"]).state == sm.QUEUED

    resumed = env.client.post(f"/v1/workers/{wid}/resume", headers=H(creds))
    assert resumed.status_code == 200 and resumed.json()["paused"] is False
    hb2 = env.client.post(f"/v1/workers/{wid}/heartbeat", headers=W(creds))
    assert hb2.json()["paused"] is False
    assert _claim(env, creds)["id"] == task["id"]
    # Owner-scoped: a foreign worker is 404.
    other = env.make_user("o")
    foreign = env.client.post(f"/v1/workers/{other['worker_id']}/pause", headers=H(creds))
    assert foreign.status_code == 404
    with env.session() as s:
        actions = {a.action for a in s.exec(select(AuditEvent)).all()}
        assert {"worker.pause", "worker.resume"} <= actions


# ---------------------------------------------------------------------------
# 3. Rate limiting on the unauthenticated routes
# ---------------------------------------------------------------------------

def test_rate_limit_refresh_429_with_retry_after(env: Env, settings_env):
    creds = env.bootstrap()
    settings_env(RATE_LIMIT_PER_MINUTE="2")
    r1 = _refresh(env, creds["refresh_token"])
    assert r1.status_code == 200
    r2 = _refresh(env, "bogus")
    assert r2.status_code == 401
    r3 = _refresh(env, "bogus")
    assert r3.status_code == 429
    assert r3.json()["error"]["code"] == "rate_limited"
    assert int(r3.headers["Retry-After"]) >= 1
    # Buckets are per route: authenticated routes are not limited at all.
    rotated = _bearer(r1.json()["access_token"])
    for _ in range(3):
        assert env.client.post("/v1/auth/device/pair/start", headers=rotated).status_code == 200


def test_rate_limit_pairing_routes(env: Env, settings_env):
    env.bootstrap()
    settings_env(RATE_LIMIT_PER_MINUTE="2")
    body = {"pairing_code": "zzzz-zzzz-zzzz", "device_type": "watch",
            "public_key": valid_public_key(), "device_name": "x"}
    codes = [
        env.client.post("/v1/auth/device/pair/finish", json=body).status_code for _ in range(3)
    ]
    assert codes == [404, 404, 429]
    wbody = {"pairing_challenge": "f" * 32, "name": "pc", "platform": "windows",
             "capabilities": []}
    codes = [
        env.client.post("/v1/workers/pair/finish", json=wbody).status_code for _ in range(3)
    ]
    assert codes == [404, 404, 429]


def test_rate_limit_bucket_refills():
    from app.ratelimit import TokenBucketLimiter

    lim = TokenBucketLimiter()
    key = ("1.2.3.4", "/v1/auth/token/refresh")
    assert lim.check(key, 2, now=0.0) == 0.0
    assert lim.check(key, 2, now=0.0) == 0.0
    wait = lim.check(key, 2, now=0.0)
    assert 0 < wait <= 30.0
    assert lim.check(key, 2, now=31.0) == 0.0  # one token refilled (2/min)
    assert lim.check(("other", key[1]), 2, now=31.0) == 0.0  # per client IP


# ---------------------------------------------------------------------------
# 4. Device public key validation + fingerprint
# ---------------------------------------------------------------------------

def test_pair_finish_validates_p256_public_key_shape(env: Env):
    creds = env.bootstrap()

    def attempt(key: str) -> tuple[int, str]:
        start = env.client.post("/v1/auth/device/pair/start", headers=H(creds)).json()
        code = start["pairing_code"]
        r = env.client.post("/v1/auth/device/pair/finish", json={
            "pairing_code": code, "device_type": "watch", "public_key": key, "device_name": "w"})
        return r.status_code, r.json().get("error", {}).get("message", "")

    status, msg = attempt("not base64!!")
    assert status == 422 and "65-byte" in msg and "not valid base64" in msg
    status, msg = attempt(base64.b64encode(bytes(32)).decode())  # what build 15 sent
    assert status == 422 and "decoded to 32 bytes" in msg
    status, msg = attempt(base64.b64encode(bytes([0x02]) + bytes(64)).decode())
    assert status == 422 and "0x02" in msg
    # A rejected attempt did not consume the code: the valid retry pairs.
    status, _ = attempt(valid_public_key())
    assert status == 200


def test_public_key_fingerprint_on_device_out(env: Env):
    creds = env.bootstrap()
    key = valid_public_key(seed=42)
    paired = _pair_device(env, creds, key=key)
    expected = __import__("hashlib").sha256(base64.b64decode(key)).hexdigest()[:16]
    me = env.client.get("/v1/me", headers=_bearer(paired["access_token"])).json()
    assert me["device"]["public_key_fingerprint"] == expected
    devices = {d["id"]: d for d in env.client.get("/v1/devices", headers=H(creds)).json()}
    assert devices[paired["device_id"]]["public_key_fingerprint"] == expected
    # The dev bootstrap keeps public_key="dev": no fingerprint, never a 500.
    assert devices[creds["device_id"]]["public_key_fingerprint"] is None
    assert "public_key" not in devices[paired["device_id"]]


# ---------------------------------------------------------------------------
# 5. Audio: cap, allowlist, retention, TTS media type
# ---------------------------------------------------------------------------

def _transcribe(env: Env, creds: dict, data: bytes, ctype: str = "audio/m4a"):
    return env.client.post(
        "/v1/audio/transcriptions",
        files={"audio": ("clip", data, ctype)}, headers=H(creds),
    )


def test_audio_over_cap_is_413(env: Env, settings_env):
    creds = env.bootstrap()
    settings_env(AUDIO_MAX_BYTES="16")
    assert _transcribe(env, creds, b"x" * 16).status_code == 200
    big = _transcribe(env, creds, b"x" * 17)
    assert big.status_code == 413 and big.json()["error"]["code"] == "payload_too_large"


def test_audio_content_type_allowlist_415(env: Env):
    creds = env.bootstrap()
    bad = _transcribe(env, creds, b"abc", "text/plain")
    assert bad.status_code == 415 and bad.json()["error"]["code"] == "unsupported_media_type"
    for ok in ("audio/wav", "audio/x-m4a", "application/octet-stream", "audio/mp4; codecs=aac"):
        assert _transcribe(env, creds, b"abc", ok).status_code == 200, ok


def test_audio_not_stored_by_default(env: Env):
    creds = env.bootstrap()
    assert _transcribe(env, creds, b"voice-bytes").status_code == 200
    with env.session() as s:
        assert s.exec(select(AudioClip)).all() == []
    store = get_blob_store()
    assert not (store.root / "audio").exists()


def test_audio_retention_stores_then_purges(env: Env, settings_env):
    creds = env.bootstrap()
    settings_env(AUDIO_RETENTION_SECONDS="3600")
    assert _transcribe(env, creds, b"keep-me").status_code == 200
    store = get_blob_store()
    with env.session() as s:
        clip = s.exec(select(AudioClip)).one()
        assert clip.device_id == creds["device_id"] and clip.size == len(b"keep-me")
        assert store.exists(clip.storage_key)
        key = clip.storage_key
        # Still fresh: the purge keeps it.
        assert purge_audio_clips(s, get_settings()) == []
        clip_id = clip.id
        clip.created_at = "2000-01-01T00:00:00.000Z"
        s.add(clip)
        s.commit()
    report = scheduler.run_tick(get_settings())
    assert report["purged_audio"] == [clip_id]
    with env.session() as s:
        assert s.exec(select(AudioClip)).all() == []
    assert not store.exists(key)
    assert store.delete(key) is False  # missing is not an error


def test_tts_media_type_per_provider(env: Env):
    creds = env.bootstrap()
    sp = env.client.post("/v1/audio/speech", json={"text": "hi"}, headers=H(creds))
    assert sp.status_code == 200 and sp.headers["content-type"] == "audio/wav"
    assert sp.content[:4] == b"RIFF"
    from app.providers.tts import ElevenLabsTTS, MockTTS, OpenAITTS

    assert MockTTS.media_type == "audio/wav"
    assert ElevenLabsTTS.media_type == OpenAITTS.media_type == "audio/mpeg"


# ---------------------------------------------------------------------------
# 6. Push: token registration + silent sends
# ---------------------------------------------------------------------------

def test_push_token_put_delete_own_device_only(env: Env):
    creds = env.bootstrap()
    did = creds["device_id"]
    body = {"token": "abc123", "platform": "ios", "environment": "sandbox"}
    put = env.client.put(f"/v1/devices/{did}/push-token", json=body, headers=H(creds))
    assert put.status_code == 204
    with env.session() as s:
        d = s.get(Device, did)
        assert (d.push_token, d.push_platform, d.push_environment) == ("abc123", "ios", "sandbox")
        assert d.push_updated_at
    listed = {d["id"]: d for d in env.client.get("/v1/devices", headers=H(creds)).json()}
    assert listed[did]["push_registered"] is True and "push_token" not in listed[did]
    # Another device of the same owner: 403. A foreign device: 404. Bad platform: 422.
    other = _pair_device(env, creds)
    r = env.client.put(f"/v1/devices/{other['device_id']}/push-token", json=body, headers=H(creds))
    assert r.status_code == 403
    foreign = env.make_user("o")
    r = env.client.put(f"/v1/devices/{foreign['device_id']}/push-token", json=body,
                       headers=H(creds))
    assert r.status_code == 404
    r = env.client.put(f"/v1/devices/{did}/push-token", json=body | {"platform": "android"},
                       headers=H(creds))
    assert r.status_code == 422
    assert env.client.delete(f"/v1/devices/{did}/push-token", headers=H(creds)).status_code == 204
    with env.session() as s:
        assert s.get(Device, did).push_token is None


def _register_two_devices(env: Env, creds: dict) -> tuple[dict, dict]:
    phone = {"token": "tok-phone", "platform": "ios", "environment": "sandbox"}
    env.client.put(f"/v1/devices/{creds['device_id']}/push-token", json=phone, headers=H(creds))
    watch_creds = _pair_device(env, creds)
    watch = {"token": "tok-watch", "platform": "watchos", "environment": "sandbox"}
    env.client.put(f"/v1/devices/{watch_creds['device_id']}/push-token", json=watch,
                   headers={"Authorization": f"Bearer {watch_creds['access_token']}"})
    return phone, watch


def test_push_01_approval_and_completion_send_one_silent_push_per_device(env: Env):
    creds = env.bootstrap()
    _register_two_devices(env, creds)
    provider = MockPushProvider()
    set_push_provider(provider)

    task = _coding_task(env, creds, requested_capabilities=["read_repo", "git_commit", "git_push"])
    _claim(env, creds)
    assert provider.sends == []  # queued/claimed never push

    ev = env.client.post(f"/v1/tasks/{task['id']}/events", json={
        "type": "task.awaiting_approval",
        "payload": {"capability": "git_push", "action_summary": "git push origin ai/x",
                    "risk_level": "git_write"},
    }, headers=W(creds))
    assert ev.status_code == 201
    assert sorted(s.token for s in provider.sends) == ["tok-phone", "tok-watch"]
    assert all(s.payload == {"aps": {"content-available": 1}} for s in provider.sends)
    assert {s.platform for s in provider.sends} == {"ios", "watchos"}
    provider.sends.clear()

    res = env.client.post(f"/v1/tasks/{task['id']}/result", json={
        "task_id": task["id"], "status": "completed", "summary": "done",
    }, headers=W(creds))
    assert res.status_code == 200 and res.json()["state"] == "completed"
    assert sorted(s.token for s in provider.sends) == ["tok-phone", "tok-watch"]


def test_push_dead_token_is_cleared_and_failures_never_fail_the_task(env: Env):
    creds = env.bootstrap()
    _register_two_devices(env, creds)
    provider = MockPushProvider(dead_tokens={"tok-watch"})
    set_push_provider(provider)
    task = _coding_task(env, creds)
    assert env.client.post(f"/v1/tasks/{task['id']}/cancel", headers=H(creds)).status_code == 202
    assert sorted(s.token for s in provider.sends) == ["tok-phone", "tok-watch"]
    with env.session() as s:
        tokens = {d.push_token for d in s.exec(select(Device)).all()}
        assert "tok-phone" in tokens and "tok-watch" not in tokens  # 410 cleared it

    # A provider that blows up must not break task finalization.
    provider.raise_on_send = True
    task2 = _coding_task(env, creds)
    assert env.client.post(f"/v1/tasks/{task2['id']}/cancel", headers=H(creds)).status_code == 202
    with env.session() as s:
        assert s.get(Task, task2["id"]).state == sm.CANCELED


def test_push_provider_selection_and_apns_lazy(settings_env):
    from app.push.service import get_push_provider

    set_push_provider(None)
    assert get_push_provider().name == "mock"
    set_push_provider(None)
    settings_env(PUSH_PROVIDER="apns")
    try:
        get_push_provider()
    except RuntimeError as exc:
        assert "APNS_KEY_ID" in str(exc)  # misconfiguration is explicit, no import at load
    else:  # pragma: no cover
        raise AssertionError("apns without keys must refuse")
    finally:
        set_push_provider(None)


# ---------------------------------------------------------------------------
# 7. Task list pagination, TaskCreate bounds, event-type allowlist
# ---------------------------------------------------------------------------

def test_task_list_pagination_newest_first_with_cursor(env: Env):
    creds = env.bootstrap()
    ids = [_coding_task(env, creds)["id"] for _ in range(5)]
    page1 = env.client.get("/v1/tasks?limit=2", headers=H(creds))
    assert page1.status_code == 200
    got1 = [t["id"] for t in page1.json()]
    assert got1 == ids[::-1][:2]
    cursor = page1.headers["X-Next-Before"]
    assert cursor == page1.json()[-1]["created_at"]
    page2 = env.client.get(f"/v1/tasks?limit=2&before={cursor}", headers=H(creds))
    got2 = [t["id"] for t in page2.json()]
    page3 = env.client.get(f"/v1/tasks?limit=2&before={page2.headers['X-Next-Before']}",
                           headers=H(creds))
    got3 = [t["id"] for t in page3.json()]
    assert got1 + got2 + got3 == ids[::-1]
    assert "X-Next-Before" not in page3.headers  # short page: no next cursor
    assert env.client.get("/v1/tasks?limit=500", headers=H(creds)).status_code == 422
    assert env.client.get("/v1/tasks?limit=0", headers=H(creds)).status_code == 422
    assert len(env.client.get("/v1/tasks", headers=H(creds)).json()) == 5


def test_task_create_bounds_422(env: Env):
    creds = env.bootstrap()
    base = {"client_request_id": new_uuid(), "task_type": "assistant.query", "instruction": "ok"}
    assert env.client.post("/v1/tasks", json=base, headers=H(creds)).status_code == 201
    bad = [
        {"instruction": "x" * 8001},
        {"max_runtime_seconds": 29},
        {"max_runtime_seconds": 86401},
        {"client_request_id": "c" * 129},
        {"client_request_id": ""},
    ]
    for extra in bad:
        body = base | {"client_request_id": new_uuid()} | extra
        r = env.client.post("/v1/tasks", json=body, headers=H(creds))
        assert r.status_code == 422, extra
    with env.session() as s:
        assert len(s.exec(select(Task)).all()) == 1
    # The edges are accepted.
    ok = base | {"client_request_id": "k" * 128, "instruction": "y" * 8000,
                 "max_runtime_seconds": 30}
    assert env.client.post("/v1/tasks", json=ok, headers=H(creds)).status_code == 201


def test_unknown_event_type_is_422(env: Env):
    creds = env.bootstrap()
    task = _coding_task(env, creds)
    _claim(env, creds)
    r = env.client.post(f"/v1/tasks/{task['id']}/events",
                        json={"type": "task.pwned", "payload": {}}, headers=W(creds))
    assert r.status_code == 422 and r.json()["error"]["code"] == "validation_error"
    evs = env.client.get(f"/v1/tasks/{task['id']}/events", headers=H(creds)).json()
    assert "task.pwned" not in {e["type"] for e in evs}
    assert env.client.post(f"/v1/tasks/{task['id']}/events",
                           json={"type": "task.progress"}, headers=W(creds)).status_code == 201


# ---------------------------------------------------------------------------
# 8. Export / delete-me
# ---------------------------------------------------------------------------

def _populate(env: Env, creds: dict) -> dict:
    """A project, a finished coding task with artifacts, a chat, an approval."""
    project = env.client.post("/v1/projects", json={
        "display_name": "demo", "worker_id": creds["worker_id"], "path_key": "secret-path-key-xyz",
    }, headers=H(creds)).json()
    task = _coding_task(env, creds, project_id=project["id"], instruction="export me",
                        requested_capabilities=["read_repo", "git_commit", "git_push"])
    _claim(env, creds)
    env.client.post(f"/v1/tasks/{task['id']}/artifacts?kind=diff", content=b"--- a\n+++ b\n",
                    headers=W(creds))
    env.client.post(f"/v1/tasks/{task['id']}/events", json={
        "type": "task.awaiting_approval",
        "payload": {"capability": "git_push", "action_summary": "git push origin ai/x",
                    "risk_level": "git_write"},
    }, headers=W(creds))
    env.client.post(f"/v1/tasks/{task['id']}/result", json={
        "task_id": task["id"], "status": "completed", "summary": "exported-summary",
    }, headers=W(creds))
    conv = env.client.post("/v1/conversations", headers=H(creds)).json()
    env.client.post(f"/v1/conversations/{conv['id']}/messages", json={"content": "hello-export"},
                    headers=H(creds))
    env.client.put(f"/v1/devices/{creds['device_id']}/push-token", json={
        "token": "push-token-secret", "platform": "ios", "environment": "sandbox",
    }, headers=H(creds))
    return {"project": project, "task": task, "conv": conv}


def test_me_export_contains_data_but_never_secrets(env: Env, settings_env):
    settings_env(ANTHROPIC_API_KEY="sk-ant-test-provider-key-123456")
    creds = env.bootstrap()
    key = valid_public_key(seed=3)
    watch = _pair_device(env, creds, key=key)
    made = _populate(env, creds)

    resp = env.client.get("/v1/me/export", headers=H(creds))
    assert resp.status_code == 200
    doc = resp.json()
    text = json.dumps(doc)

    # What is there.
    assert doc["user"]["id"] == creds["user_id"]
    assert {d["id"] for d in doc["devices"]} == {creds["device_id"], watch["device_id"]}
    assert [p["display_name"] for p in doc["projects"]] == ["demo"]
    assert [t["id"] for t in doc["tasks"]] == [made["task"]["id"]]
    assert doc["tasks"][0]["result"]["summary"] == "exported-summary"
    assert doc["tasks"][0]["artifacts"][0]["kind"] == "diff"
    assert doc["conversations"][0]["messages"][0]["content"] == "hello-export"
    assert doc["approvals"][0]["action_summary"] == "git push origin ai/x"
    assert {e["action"] for e in doc["audit_events"]} >= {"task.create", "me.export"}

    # What must never be there: tokens, their hashes, keys, push tokens, paths.
    forbidden = [
        creds["access_token"], creds["refresh_token"], creds["worker_token"],
        token_hash(creds["access_token"]), token_hash(creds["refresh_token"]),
        token_hash(creds["worker_token"]),
        watch["access_token"], watch["refresh_token"], token_hash(watch["access_token"]),
        key, "secret-path-key-xyz", "push-token-secret", "sk-ant-test-provider-key-123456",
    ]
    for secret in forbidden:
        assert secret not in text, secret
    for bad_key in ("path_key", "public_key", "push_token", "token_hash", "nonce", "action_hash"):
        assert f'"{bad_key}"' not in text, bad_key
    # Another owner's data is not in it.
    other = env.make_user("o")
    their = env.client.post("/v1/tasks", json={
        "client_request_id": new_uuid(), "task_type": "assistant.query",
        "instruction": "theirs-only",
    }, headers=H(other))
    assert their.status_code == 201
    assert "theirs-only" not in json.dumps(env.client.get("/v1/me/export", headers=H(creds)).json())


def test_delete_me_removes_rows_and_blobs_and_kills_tokens(env: Env):
    creds = env.bootstrap()
    watch = _pair_device(env, creds)
    made = _populate(env, creds)
    other = env.make_user("o")
    their_task = env.client.post("/v1/tasks", json={
        "client_request_id": new_uuid(), "task_type": "assistant.query", "instruction": "keep",
    }, headers=H(other)).json()

    with env.session() as s:
        keys = [a.storage_key for a in s.exec(
            select(Artifact).where(Artifact.task_id == made["task"]["id"])).all()]
        assert keys and all(get_blob_store().exists(k) for k in keys)
        users_before = len(s.exec(select(User)).all())

    assert env.client.delete("/v1/me", headers=H(creds)).status_code == 204

    # Every old credential is dead.
    assert env.client.get("/v1/me", headers=H(creds)).status_code == 401
    assert env.client.get("/v1/me", headers=_bearer(watch["access_token"])).status_code == 401
    assert _refresh(env, creds["refresh_token"]).status_code == 401
    assert env.client.post(f"/v1/workers/{creds['worker_id']}/heartbeat",
                           headers=W(creds)).status_code == 401

    with env.session() as s:
        assert s.get(User, creds["user_id"]) is None
        assert s.exec(select(Device).where(Device.user_id == creds["user_id"])).all() == []
        assert s.exec(select(Worker).where(Worker.user_id == creds["user_id"])).all() == []
        assert s.exec(select(Task).where(Task.owner_id == creds["user_id"])).all() == []
        assert s.exec(select(TaskLease)).all() == []
        assert s.get(Artifact, made["task"]["id"]) is None
        assert len(s.exec(select(User)).all()) == users_before - 1
        # The deletion itself is audited, nothing else of the owner's remains.
        audits = s.exec(select(AuditEvent)).all()
        assert [a.action for a in audits if a.resource_id == creds["user_id"]] == ["me.delete"]
        assert not any(a.actor_id == creds["device_id"] and a.action != "me.delete" for a in audits)
    for k in keys:
        assert not get_blob_store().exists(k)
    # The other owner is untouched.
    assert env.client.get(f"/v1/tasks/{their_task['id']}", headers=H(other)).status_code == 200


# ---------------------------------------------------------------------------
# 9. Migrations
# ---------------------------------------------------------------------------

def test_migration_adds_phase6_columns_and_tables(tmp_path):
    from sqlalchemy import create_engine, text

    from app.db import init_db

    engine = create_engine(f"sqlite:///{(tmp_path / 'old.db').as_posix()}")
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE device_sessions (id TEXT PRIMARY KEY, device_id TEXT NOT NULL, "
            "access_token_hash TEXT NOT NULL, refresh_token_hash TEXT NOT NULL, "
            "expires_at TEXT NOT NULL, revoked_at TEXT)"
        ))
        conn.execute(text(
            "CREATE TABLE workers (id TEXT PRIMARY KEY, user_id TEXT NOT NULL, name TEXT, "
            "platform TEXT, capabilities TEXT, token_hash TEXT, last_heartbeat TEXT, "
            "revoked_at TEXT)"
        ))
        conn.execute(text(
            "CREATE TABLE devices (id TEXT PRIMARY KEY, user_id TEXT NOT NULL, type TEXT NOT NULL, "
            "name TEXT, public_key TEXT, last_seen_at TEXT, revoked_at TEXT)"
        ))
        conn.execute(text("INSERT INTO workers (id, user_id) VALUES ('w1', 'u')"))
    init_db(engine)
    with engine.begin() as conn:
        scols = {r[1] for r in conn.exec_driver_sql("PRAGMA table_info(device_sessions)")}
        wcols = {r[1] for r in conn.exec_driver_sql("PRAGMA table_info(workers)")}
        dcols = {r[1] for r in conn.exec_driver_sql("PRAGMA table_info(devices)")}
        tables = {r[0] for r in conn.exec_driver_sql(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        row = conn.execute(text("SELECT paused_at, previous_token_hash FROM workers")).one()
    assert {"refresh_expires_at", "previous_refresh_hash"} <= scols
    assert {"previous_token_hash", "previous_token_expires_at", "paused_at"} <= wcols
    assert {"push_token", "push_platform", "push_environment", "push_updated_at"} <= dcols
    assert "audio_clips" in tables
    assert tuple(row) == (None, None)


def test_phase6_settings_defaults():
    s = get_settings()
    assert s.worker_token_grace_seconds == 60
    assert s.rate_limit_per_minute == 10
    assert s.audio_max_bytes == 2 * 1024 * 1024
    assert s.audio_retention_seconds == 0
    assert s.push_provider == "mock"
    assert s.secrets_backend == "env"
    assert iso().endswith("Z")
