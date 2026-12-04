"""Phase 3 — artifacts (BUILD_SPEC §11): the worker uploads the real diff and
command logs; the owner lists and downloads them; bytes are opaque."""

from __future__ import annotations

import json

from sqlmodel import create_engine, select

from app.config import get_settings
from app.db import Artifact, AuditEvent, init_db

from .conftest import Env, new_uuid

DIFF = b"diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n"
LOG = b"============ 3 passed in 0.01s ============\n"


def _create(env: Env, creds: dict) -> str:
    body = {
        "client_request_id": new_uuid(),
        "task_type": "coding.request",
        "instruction": "fix the failing tests",
        "requested_capabilities": ["read_repo", "edit_branch", "run_tests"],
    }
    resp = env.client.post("/v1/tasks", json=body, headers=Env.dev_headers(creds))
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def _claim(env: Env, creds: dict) -> None:
    r = env.client.get(
        f"/v1/workers/next-task?worker_id={creds['worker_id']}&wait=0",
        headers=Env.worker_headers(creds),
    )
    assert r.status_code == 200, r.text


def _upload(env: Env, creds: dict, tid: str, kind: str, data: bytes, name: str | None = None,
            headers: dict | None = None):
    qs = f"kind={kind}" + (f"&name={name}" if name else "")
    return env.client.post(
        f"/v1/tasks/{tid}/artifacts?{qs}",
        content=data,
        headers={**Env.worker_headers(creds), "Content-Type": "application/octet-stream",
                 **(headers or {})},
    )


# --- happy path ------------------------------------------------------------------

def test_upload_list_download_roundtrip(env: Env):
    creds = env.bootstrap()
    tid = _create(env, creds)
    _claim(env, creds)

    d = _upload(env, creds, tid, "diff", DIFF)
    assert d.status_code == 201, d.text
    diff_meta = d.json()
    assert diff_meta["kind"] == "diff"
    assert diff_meta["name"] == "patch.diff"  # default name
    assert diff_meta["size"] == len(DIFF)
    assert diff_meta["task_id"] == tid
    assert len(diff_meta["content_hash"]) == 64

    lg = _upload(env, creds, tid, "log", LOG, name="unit-tests.log")
    assert lg.status_code == 201, lg.text
    log_meta = lg.json()
    assert log_meta["name"] == "unit-tests.log"
    assert log_meta["size"] == len(LOG)

    listed = env.client.get(f"/v1/tasks/{tid}/artifacts", headers=Env.dev_headers(creds))
    assert listed.status_code == 200
    assert [a["id"] for a in listed.json()] == [diff_meta["id"], log_meta["id"]]
    assert listed.json()[0] == diff_meta

    got = env.client.get(
        f"/v1/tasks/{tid}/artifacts/{diff_meta['id']}", headers=Env.dev_headers(creds)
    )
    assert got.status_code == 200
    assert got.content == DIFF
    assert got.headers["content-type"] == "text/x-diff; charset=utf-8"
    assert got.headers["x-content-type-options"] == "nosniff"
    assert got.headers["content-disposition"] == 'inline; filename="patch.diff"'

    got_log = env.client.get(
        f"/v1/tasks/{tid}/artifacts/{log_meta['id']}", headers=Env.dev_headers(creds)
    )
    assert got_log.status_code == 200
    assert got_log.content == LOG
    assert got_log.headers["content-type"] == "text/plain; charset=utf-8"
    assert got_log.headers["content-disposition"] == 'inline; filename="unit-tests.log"'

    # The worker executing the task may also read (it needs the ids for the result).
    as_worker = env.client.get(f"/v1/tasks/{tid}/artifacts", headers=Env.worker_headers(creds))
    assert as_worker.status_code == 200 and len(as_worker.json()) == 2

    # Audit: upload recorded with size/kind, never the content.
    with env.session() as s:
        rows = s.exec(select(AuditEvent).where(AuditEvent.action == "artifact.upload")).all()
        assert len(rows) == 2
        for row in rows:
            detail = json.loads(row.detail)
            assert detail["kind"] in ("diff", "log") and detail["size"] > 0
            assert "x = 2" not in row.detail and "passed" not in row.detail


def test_default_log_name_and_task_detail_artifacts(env: Env):
    creds = env.bootstrap()
    tid = _create(env, creds)
    _claim(env, creds)
    lg = _upload(env, creds, tid, "log", LOG)
    assert lg.status_code == 201 and lg.json()["name"] == "log.txt"
    d = _upload(env, creds, tid, "diff", DIFF).json()

    # Result references the real ids; TaskDetail carries the metadata, and the
    # internal "result" artifact never shows up.
    r = env.client.post(
        f"/v1/tasks/{tid}/result",
        json={"task_id": tid, "status": "completed", "summary": "done",
              "files_changed": ["a.py"], "artifacts": [d["id"], lg.json()["id"]],
              "review_required": True},
        headers=Env.worker_headers(creds),
    )
    assert r.status_code == 200, r.text
    detail = env.client.get(f"/v1/tasks/{tid}", headers=Env.dev_headers(creds)).json()
    assert detail["state"] == "completed"
    assert [a["kind"] for a in detail["artifacts"]] == ["log", "diff"]
    assert detail["result"]["artifacts"] == [d["id"], lg.json()["id"]]

    listed = env.client.get(f"/v1/tasks/{tid}/artifacts", headers=Env.dev_headers(creds)).json()
    assert {a["kind"] for a in listed} == {"log", "diff"}
    with env.session() as s:
        result_rows = s.exec(
            select(Artifact).where(Artifact.task_id == tid, Artifact.kind == "result")
        ).all()
        assert len(result_rows) == 1
        assert result_rows[0].name == "result.json" and result_rows[0].size > 0
        # And the internal artifact cannot be downloaded as a file.
        hidden = env.client.get(
            f"/v1/tasks/{tid}/artifacts/{result_rows[0].id}", headers=Env.dev_headers(creds)
        )
        assert hidden.status_code == 404


def test_reupload_identical_bytes_is_idempotent(env: Env):
    creds = env.bootstrap()
    tid = _create(env, creds)
    _claim(env, creds)
    first = _upload(env, creds, tid, "diff", DIFF)
    second = _upload(env, creds, tid, "diff", DIFF)
    assert first.status_code == 201 and second.status_code == 201
    assert first.json()["id"] == second.json()["id"]
    assert len(env.client.get(
        f"/v1/tasks/{tid}/artifacts", headers=Env.dev_headers(creds)).json()) == 1
    # Same bytes as a different kind is a different artifact.
    as_log = _upload(env, creds, tid, "log", DIFF)
    assert as_log.status_code == 201 and as_log.json()["id"] != first.json()["id"]


# --- validation -------------------------------------------------------------------

def test_over_cap_is_413_and_stores_nothing(env: Env):
    creds = env.bootstrap()
    tid = _create(env, creds)
    _claim(env, creds)
    cap = get_settings().artifact_max_bytes
    assert cap == 5 * 1024 * 1024
    r = _upload(env, creds, tid, "diff", b"x" * (cap + 1))
    assert r.status_code == 413
    assert r.json()["error"]["code"] == "payload_too_large"
    assert "request_id" in r.json()["error"]
    with env.session() as s:
        assert s.exec(select(Artifact).where(Artifact.task_id == tid)).all() == []
    # Exactly the cap is accepted.
    ok = _upload(env, creds, tid, "diff", b"x" * cap)
    assert ok.status_code == 201 and ok.json()["size"] == cap


def test_cap_is_configurable(env: Env, settings_env):
    settings_env(ARTIFACT_MAX_BYTES="10")
    creds = env.bootstrap()
    tid = _create(env, creds)
    _claim(env, creds)
    assert _upload(env, creds, tid, "log", b"0123456789").status_code == 201
    assert _upload(env, creds, tid, "log", b"01234567890").status_code == 413


def test_unknown_kind_is_422(env: Env):
    creds = env.bootstrap()
    tid = _create(env, creds)
    _claim(env, creds)
    r = _upload(env, creds, tid, "result", DIFF)
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "validation_error"
    assert _upload(env, creds, tid, "audio", DIFF).status_code == 422
    missing = env.client.post(
        f"/v1/tasks/{tid}/artifacts", content=DIFF, headers=Env.worker_headers(creds)
    )
    assert missing.status_code == 422


def test_unsafe_name_is_422(env: Env):
    creds = env.bootstrap()
    tid = _create(env, creds)
    _claim(env, creds)
    for bad in ("../etc/passwd", "a/b.log", 'x".log', ".hidden", "a%0d%0ab"):
        r = _upload(env, creds, tid, "log", LOG, name=bad)
        assert r.status_code == 422, bad


# --- authorization --------------------------------------------------------------

def test_cross_user_cannot_list_or_download(env: Env):
    creds = env.bootstrap()
    other = env.make_user("other")
    tid = _create(env, creds)
    _claim(env, creds)
    aid = _upload(env, creds, tid, "diff", DIFF).json()["id"]

    r = env.client.get(f"/v1/tasks/{tid}/artifacts", headers=Env.dev_headers(other))
    assert r.status_code == 403
    r = env.client.get(f"/v1/tasks/{tid}/artifacts/{aid}", headers=Env.dev_headers(other))
    assert r.status_code == 403
    assert b"x = 2" not in r.content and "patch.diff" not in r.text
    # Other user's worker cannot upload to it either.
    r = _upload(env, other, tid, "log", LOG)
    assert r.status_code == 403
    # Device tokens cannot upload (worker-only route).
    r = env.client.post(
        f"/v1/tasks/{tid}/artifacts?kind=log", content=LOG, headers=Env.dev_headers(creds)
    )
    assert r.status_code == 401


def test_worker_of_another_task_is_403(env: Env):
    creds = env.bootstrap()
    tid = _create(env, creds)
    _claim(env, creds)  # assigned to the bootstrap worker
    # A second worker of the SAME user is still not the executing worker.
    with env.session() as s:
        from app.db import Worker
        from app.ids import iso, new_id
        from app.security import issue_worker_token

        w = Worker(id=new_id(), user_id=creds["user_id"], name="w2", platform="linux",
                   capabilities="[]", last_heartbeat=iso())
        s.add(w)
        token = issue_worker_token(s, w)
        s.commit()
        other_worker = {"worker_id": w.id, "worker_token": token}
    r = _upload(env, other_worker, tid, "diff", DIFF)
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "forbidden"
    r = env.client.get(f"/v1/tasks/{tid}/artifacts", headers=Env.worker_headers(other_worker))
    assert r.status_code == 403


def test_artifact_of_another_task_is_404(env: Env):
    creds = env.bootstrap()
    t1 = _create(env, creds)
    t2 = _create(env, creds)
    _claim(env, creds)
    _claim(env, creds)
    aid = _upload(env, creds, t1, "diff", DIFF).json()["id"]
    r = env.client.get(f"/v1/tasks/{t2}/artifacts/{aid}", headers=Env.dev_headers(creds))
    assert r.status_code == 404
    r = env.client.get(f"/v1/tasks/{t1}/artifacts/nope", headers=Env.dev_headers(creds))
    assert r.status_code == 404
    assert env.client.get(
        f"/v1/tasks/{t2}/artifacts", headers=Env.dev_headers(creds)).json() == []


# --- migration ------------------------------------------------------------------

def test_migration_adds_name_and_size(tmp_path):
    """A pre-Phase-3 artifacts table gains name/size; result rows get result.json."""
    db_file = tmp_path / "old.db"
    engine = create_engine(f"sqlite:///{db_file.as_posix()}")
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE artifacts (id TEXT PRIMARY KEY, task_id TEXT NOT NULL, "
            "kind TEXT NOT NULL, storage_key TEXT NOT NULL, content_hash TEXT, "
            "created_at TEXT NOT NULL)"
        )
        conn.exec_driver_sql(
            "INSERT INTO artifacts VALUES ('a1', 't1', 'result', 'result/abc', 'abc', 'now')"
        )
    init_db(engine)
    with engine.begin() as conn:
        cols = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(artifacts)")}
        assert {"name", "size"} <= cols
        name, size = conn.exec_driver_sql(
            "SELECT name, size FROM artifacts WHERE id = 'a1'"
        ).one()
        assert name == "result.json" and size == 0
    init_db(engine)  # idempotent
