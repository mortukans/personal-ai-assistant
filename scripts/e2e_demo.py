#!/usr/bin/env python
"""End-to-end integration demo: backend <-> PC worker, mock adapter, real git/tests.

Stands up the FastAPI backend and the PC worker as live local processes, registers a
disposable git repo as a project, and drives the full task lifecycle on this machine:

  create -> queued -> claimed (lease) -> running -> events -> machine-verified
  CodingResult (real git diff + real test exit codes) -> truthful terminal state.

It exercises: a successful coding task, idempotency (JOB-01), a truthful failure
(CODE-04 path), and explicit cancellation (JOB-03). No credentials, fully offline.

Run from the repo root:  python scripts/e2e_demo.py
Exit code 0 = all checks passed.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx


def _rmtree(path: Path) -> None:
    """Remove a tree, clearing Windows read-only .git files first."""
    def _onerror(func, p, _exc):
        try:
            os.chmod(p, stat.S_IWRITE)
            func(p)
        except OSError:
            pass
    if not path.exists():
        return
    try:
        shutil.rmtree(path, onexc=_onerror)  # py3.12+
    except TypeError:  # pragma: no cover - older python
        shutil.rmtree(path, onerror=lambda f, p, e: _onerror(f, p, e))

ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = ROOT / "services" / "backend"
WORKER_DIR = ROOT / "services" / "pc-worker"
VAR = ROOT / "var"
DEMO_REPO = VAR / "demo-repo"
PORT = 8077
BASE = f"http://localhost:{PORT}"

PASS = "PASS"
FAIL = "FAIL"
results: list[tuple[str, str, str]] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    results.append((PASS if ok else FAIL, name, detail))
    print(f"  [{PASS if ok else FAIL}] {name}" + (f" — {detail}" if detail else ""))
    return ok


def git(*args: str, cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def make_demo_repo() -> None:
    _rmtree(DEMO_REPO)
    DEMO_REPO.mkdir(parents=True, exist_ok=True)
    (DEMO_REPO / "test_demo.py").write_text(
        "def test_math():\n    assert 1 + 1 == 2\n", encoding="utf-8"
    )
    (DEMO_REPO / "README.md").write_text("# Disposable demo repo\n", encoding="utf-8")
    git("init", "-q", "-b", "main", cwd=DEMO_REPO)
    git("config", "user.email", "dev@example.com", cwd=DEMO_REPO)
    git("config", "user.name", "dev", cwd=DEMO_REPO)
    git("add", "-A", cwd=DEMO_REPO)
    git("commit", "-q", "-m", "seed", cwd=DEMO_REPO)


def wait_health(timeout: float = 40.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            r = httpx.get(f"{BASE}/health", timeout=2)
            if r.status_code == 200:
                return True
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    return False


def poll_terminal(client: httpx.Client, task_id: str, timeout: float = 90.0) -> dict:
    """Poll a task to a terminal state, tolerating transient errors like a real client."""
    terminal = {"completed", "failed", "canceled", "expired"}
    deadline = time.time() + timeout
    last: dict = {}
    while time.time() < deadline:
        try:
            r = client.get(f"{BASE}/v1/tasks/{task_id}")
            if r.status_code == 200:
                last = r.json()
                if last.get("state") in terminal:
                    return last
            # transient (429/5xx/occasional contention): back off and retry
        except httpx.HTTPError:
            pass
        time.sleep(0.75)
    return last


def main() -> int:
    VAR.mkdir(exist_ok=True)
    backend_log = open(VAR / "e2e-backend.log", "w", encoding="utf-8")
    worker_log = open(VAR / "e2e-worker.log", "w", encoding="utf-8")
    backend = worker = None
    try:
        print("1. Disposable git repo")
        make_demo_repo()
        check("git repo created with a committed passing test", (DEMO_REPO / ".git").is_dir())

        print("2. Start backend")
        backend = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(PORT),
             "--log-level", "warning"],
            cwd=BACKEND_DIR, stdout=backend_log, stderr=subprocess.STDOUT,
        )
        if not check("backend healthy on :%d" % PORT, wait_health()):
            return 1

        api = httpx.Client(timeout=10)

        print("3. Bootstrap dev identity + worker")
        boot = api.post(f"{BASE}/v1/auth/dev/bootstrap").json()
        access = boot["access_token"]
        worker_id = boot["worker_id"]
        worker_token = boot["worker_token"]
        auth = {"Authorization": f"Bearer {access}"}
        api.headers.update(auth)  # default auth for every call, incl. poll_terminal
        check("bootstrap returned access + worker tokens", bool(access and worker_token))

        print("4. Register disposable repo as a project")
        proj = api.post(f"{BASE}/v1/projects", headers=auth, json={
            "display_name": "Demo repo", "worker_id": worker_id, "path_key": "demo",
        }).json()
        project_id = proj["id"]
        check("project created", bool(project_id), f"id={project_id}")

        print("5. Start worker (mock adapter, outbound-only)")
        wenv = dict(os.environ)
        repo_map = {"demo": str(DEMO_REPO), project_id: str(DEMO_REPO)}
        cmd_map = {k: {"unit-tests": ["python", "-m", "pytest", "-q"]} for k in ("demo", project_id)}
        wenv.update(
            BACKEND_URL=BASE, WORKER_TOKEN=worker_token, WORKER_ID=worker_id,
            CLAUDE_ADAPTER="mock", WORKSPACE_ROOTS=str(VAR),
            WORKER_PROJECTS=json.dumps(repo_map),
            WORKER_PROJECT_COMMANDS=json.dumps(cmd_map),
            WORKER_POLL_TIMEOUT_SECONDS="5", WORKER_HEARTBEAT_SECONDS="5",
        )
        worker = subprocess.Popen(
            [sys.executable, "-m", "worker.main"],
            cwd=WORKER_DIR, stdout=worker_log, stderr=subprocess.STDOUT, env=wenv,
        )
        time.sleep(2.0)
        check("worker process alive", worker.poll() is None)

        caps = ["read_repo", "edit_branch", "run_tests"]

        # --- TEST A: successful coding task --------------------------------
        print("6. Submit a successful coding task")
        crid = str(uuid.uuid4())
        t = api.post(f"{BASE}/v1/tasks", headers=auth, json={
            "client_request_id": crid, "project_id": project_id, "worker_id": worker_id,
            "task_type": "coding.request",
            "instruction": "Add a short note and run the unit tests.",
            "requested_capabilities": caps, "max_runtime_seconds": 60, "requires_review": True,
        })
        task = t.json()
        task_id = task["id"]
        detail = poll_terminal(api, task_id)
        res = detail.get("result") or {}
        tr = (res.get("test_results") or [{}])[0]
        check("task reached completed", detail.get("state") == "completed", f"state={detail.get('state')}")
        check("worker captured a real file change",
              "AI_TASK_NOTES.md" in (res.get("files_changed") or []),
              f"files_changed={res.get('files_changed')}")
        check("real test exit code recorded == 0", tr.get("exit_code") == 0,
              f"test_results={res.get('test_results')}")
        check("isolated branch used", str(res.get("branch", "")).startswith("ai/task-"),
              f"branch={res.get('branch')}")
        check("no auto-commit / no auto-push", res.get("commit_created") is False and res.get("pushed") is False)
        ev = api.get(f"{BASE}/v1/tasks/{task_id}/events", headers=auth, params={"after": 0}).json()
        types = [e["type"] for e in ev]
        check("lifecycle events present & ordered",
              types[:1] == ["task.created"] and "task.test_run.completed" in types and types[-1] == "task.completed",
              " -> ".join(types))

        # --- TEST B: idempotency (JOB-01) ----------------------------------
        print("7. Resubmit same client_request_id (idempotency)")
        t2 = api.post(f"{BASE}/v1/tasks", headers=auth, json={
            "client_request_id": crid, "project_id": project_id, "worker_id": worker_id,
            "task_type": "coding.request", "instruction": "dup", "requested_capabilities": caps,
        })
        check("same client_request_id => same task (JOB-01)",
              t2.json().get("id") == task_id and t2.status_code == 200,
              f"status={t2.status_code} id={t2.json().get('id')}")

        # --- TEST C: truthful failure (CODE-04 path) -----------------------
        print("8. Submit a failing task")
        tf = api.post(f"{BASE}/v1/tasks", headers=auth, json={
            "client_request_id": str(uuid.uuid4()), "project_id": project_id, "worker_id": worker_id,
            "task_type": "coding.request", "instruction": "Make this fail.",
            "requested_capabilities": caps, "max_runtime_seconds": 60, "requires_review": True,
        }).json()
        df = poll_terminal(api, tf["id"])
        check("failing task reported failed truthfully", df.get("state") == "failed", f"state={df.get('state')}")

        # --- TEST D: explicit cancellation (JOB-03) ------------------------
        print("9. Submit a long task, then cancel it")
        tc = api.post(f"{BASE}/v1/tasks", headers=auth, json={
            "client_request_id": str(uuid.uuid4()), "project_id": project_id, "worker_id": worker_id,
            "task_type": "coding.request", "instruction": "Please hang for a while.",
            "requested_capabilities": caps, "max_runtime_seconds": 120, "requires_review": True,
        }).json()
        time.sleep(3.0)
        api.post(f"{BASE}/v1/tasks/{tc['id']}/cancel", headers=auth)
        dc = poll_terminal(api, tc["id"], timeout=30)
        check("explicitly cancelled task ends canceled (JOB-03)", dc.get("state") == "canceled", f"state={dc.get('state')}")

        api.close()
        return 0 if all(r[0] == PASS for r in results) else 1
    finally:
        for proc in (worker, backend):
            if proc and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
        backend_log.close()
        worker_log.close()
        print("\n=== SUMMARY ===")
        for status, name, _ in results:
            print(f"  [{status}] {name}")
        passed = sum(1 for r in results if r[0] == PASS)
        print(f"  {passed}/{len(results)} checks passed")
        if any(r[0] == FAIL for r in results):
            print(f"\n  backend log: {VAR / 'e2e-backend.log'}")
            print(f"  worker  log: {VAR / 'e2e-worker.log'}")


if __name__ == "__main__":
    raise SystemExit(main())
