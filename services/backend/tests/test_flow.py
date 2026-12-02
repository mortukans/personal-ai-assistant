"""End-to-end happy path + health + voice + conversations (all offline/mock)."""

from __future__ import annotations

from .conftest import Env, new_uuid


def test_health_public(env: Env):
    resp = env.client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["version"]
    assert body["time"].endswith("Z")


def test_full_coding_task_loop(env: Env):
    creds = env.bootstrap()
    # Project (path_key stays logical).
    project = env.client.post(
        "/v1/projects",
        json={"display_name": "demo", "worker_id": creds["worker_id"], "path_key": "demo-repo"},
        headers=Env.dev_headers(creds),
    ).json()

    task = env.client.post(
        "/v1/tasks",
        json={
            "client_request_id": new_uuid(),
            "task_type": "coding.request",
            "project_id": project["id"],
            "worker_id": creds["worker_id"],
            "instruction": "fix failing tests",
            "requested_capabilities": ["read_repo", "edit_branch", "run_tests"],
        },
        headers=Env.dev_headers(creds),
    ).json()
    tid = task["id"]

    # Worker claims; ClaimedTask carries lease + granted caps + path_key.
    claim = env.client.get(
        f"/v1/workers/next-task?worker_id={creds['worker_id']}",
        headers=Env.worker_headers(creds),
    ).json()
    assert claim["state"] == "claimed"
    assert claim["lease_expiry"]
    assert claim["path_key"] == "demo-repo"
    assert "run_tests" in claim["granted_capabilities"]

    # Worker heartbeat extends the lease.
    hb = env.client.post(
        f"/v1/workers/{creds['worker_id']}/heartbeat", headers=Env.worker_headers(creds)
    )
    assert hb.json()["ok"] is True

    # Worker progress + machine-verified result.
    for ev in ("task.started", "task.analyzing", "task.modifying", "task.test_run.completed"):
        env.client.post(
            f"/v1/tasks/{tid}/events",
            json={"type": ev, "payload": {"passed": 12, "failed": 0}},
            headers=Env.worker_headers(creds),
        )
    result = env.client.post(
        f"/v1/tasks/{tid}/result",
        json={
            "task_id": tid,
            "status": "completed",
            "project_id": project["id"],
            "branch": f"ai/task-{tid}",
            "summary": "fixed",
            "files_changed": ["app/dates.py"],
            "test_results": [{"command_id": "unit", "passed": 12, "failed": 0, "exit_code": 0}],
            "review_required": True,
            "commit_created": False,
            "pushed": False,
        },
        headers=Env.worker_headers(creds),
    )
    assert result.status_code == 200
    detail = result.json()
    assert detail["state"] == "completed"
    assert detail["branch"] == f"ai/task-{tid}"
    assert detail["result"]["summary"] == "fixed"

    # Task list is owner-scoped and filterable by status.
    done = env.client.get("/v1/tasks?status=completed", headers=Env.dev_headers(creds)).json()
    assert any(t["id"] == tid for t in done)


def test_conversation_and_voice_mock(env: Env):
    creds = env.bootstrap()
    conv = env.client.post("/v1/conversations", headers=Env.dev_headers(creds)).json()
    msg = env.client.post(
        f"/v1/conversations/{conv['id']}/messages",
        json={"content": "hello assistant"},
        headers=Env.dev_headers(creds),
    ).json()
    assert msg["role"] == "assistant"
    assert msg["provider"] == "mock"

    history = env.client.get(
        f"/v1/conversations/{conv['id']}/messages", headers=Env.dev_headers(creds)
    ).json()
    assert [m["role"] for m in history] == ["user", "assistant"]

    # STT (multipart) + TTS, both mock/offline.
    tr = env.client.post(
        "/v1/audio/transcriptions",
        files={"audio": ("clip.m4a", b"\x00\x01\x02fake-audio", "audio/m4a")},
        data={"locale": "en-US"},
        headers=Env.dev_headers(creds),
    )
    assert tr.status_code == 200
    assert tr.json()["transcript"]

    sp = env.client.post(
        "/v1/audio/speech",
        json={"text": "hello there", "voice": "marin"},
        headers=Env.dev_headers(creds),
    )
    assert sp.status_code == 200
    assert sp.headers["content-type"].startswith("audio/")
    assert len(sp.content) > 0


def test_token_refresh_rotates(env: Env):
    creds = env.bootstrap()
    resp = env.client.post(
        "/v1/auth/token/refresh", json={"refresh_token": creds["refresh_token"]}
    )
    assert resp.status_code == 200
    rotated = resp.json()
    assert rotated["access_token"] != creds["access_token"]
    # New access token works.
    me = env.client.get("/v1/me", headers={"Authorization": f"Bearer {rotated['access_token']}"})
    assert me.status_code == 200
