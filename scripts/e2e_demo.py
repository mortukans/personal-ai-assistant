#!/usr/bin/env python
"""End-to-end integration proof: backend <-> PC worker, mock adapter, real git/tests.

Stands up the FastAPI backend and the PC worker as live local processes, registers a
disposable git repo as a project, and drives the full task lifecycle on this machine.

Checks (all offline, no credentials):
  A  successful coding task: isolated branch, real diff, real test exit code, ordered events
  B  idempotency (JOB-01)                 C  truthful failure (CODE-04 path)
  D  explicit cancellation (JOB-03)       E  false-success guard: a worker `task.completed`
                                             EVENT must not finalize without a result
  F  SSE stays open and tails events to completion
  G  `next-task` is a real long-poll (204 only after `wait`)
  H  the user's max_runtime_seconds reaches the worker and is enforced
  I  crash recovery (JOB-02, live): kill the worker mid-task, the scheduler re-queues it,
     a restarted worker completes attempt 2
  J  real artifacts: the diff and command logs are uploaded, listed, downloadable (Phase 3)
  L  edit retention: git_commit granted -> branch-local commit kept; otherwise branch deleted

Run from the repo root:  python scripts/e2e_demo.py      (exit 0 = all checks passed)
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

ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = ROOT / "services" / "backend"
WORKER_DIR = ROOT / "services" / "pc-worker"
VAR = ROOT / "var"
DEMO_REPO = VAR / "demo-repo"
PORT = 8077
BASE = f"http://localhost:{PORT}"
LEASE_SECONDS = 6  # short lease so the recovery drill finishes in seconds

PASS, FAIL = "PASS", "FAIL"
results: list[tuple[str, str, str]] = []
TERMINAL = {"completed", "failed", "canceled", "expired"}


def check(name: str, ok: bool, detail: str = "") -> bool:
    results.append((PASS if ok else FAIL, name, detail))
    print(f"  [{PASS if ok else FAIL}] {name}" + (f" — {detail}" if detail else ""))
    return ok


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
    except TypeError:  # pragma: no cover
        shutil.rmtree(path, onerror=lambda f, p, e: _onerror(f, p, e))


def git(*args: str, cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def make_demo_repo() -> None:
    _rmtree(DEMO_REPO)
    DEMO_REPO.mkdir(parents=True, exist_ok=True)
    (DEMO_REPO / "test_demo.py").write_text("def test_math():\n    assert 1 + 1 == 2\n", encoding="utf-8")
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
            if httpx.get(f"{BASE}/health", timeout=2).status_code == 200:
                return True
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    return False


def get_detail(client: httpx.Client, task_id: str) -> dict:
    try:
        r = client.get(f"{BASE}/v1/tasks/{task_id}")
        return r.json() if r.status_code == 200 else {}
    except httpx.HTTPError:
        return {}


def poll_until(client: httpx.Client, task_id: str, states: set[str], timeout: float) -> dict:
    """Poll a task until its state is in `states`, tolerating transient errors."""
    deadline = time.time() + timeout
    last: dict = {}
    while time.time() < deadline:
        d = get_detail(client, task_id)
        if d:
            last = d
            if d.get("state") in states:
                return d
        time.sleep(0.5)
    return last


def poll_terminal(client: httpx.Client, task_id: str, timeout: float = 90.0) -> dict:
    return poll_until(client, task_id, TERMINAL, timeout)


def events(client: httpx.Client, task_id: str) -> list[dict]:
    r = client.get(f"{BASE}/v1/tasks/{task_id}/events", params={"after": 0})
    return r.json() if r.status_code == 200 else []


def main() -> int:
    VAR.mkdir(exist_ok=True)
    backend_log = open(VAR / "e2e-backend.log", "w", encoding="utf-8")
    worker_log = open(VAR / "e2e-worker.log", "a", encoding="utf-8")
    backend = worker = None

    def start_worker(wenv: dict, mock_mode: str | None = None) -> subprocess.Popen:
        env = dict(wenv)
        if mock_mode:
            env["WORKER_MOCK_MODE"] = mock_mode
        return subprocess.Popen([sys.executable, "-m", "worker.main"], cwd=WORKER_DIR,
                                stdout=worker_log, stderr=subprocess.STDOUT, env=env)

    def stop(proc: subprocess.Popen | None) -> None:
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()

    try:
        print("1. Disposable git repo")
        make_demo_repo()
        check("git repo created with a committed passing test", (DEMO_REPO / ".git").is_dir())

        print("2. Start backend (dev routes on, short lease for the recovery drill)")
        benv = dict(os.environ)
        benv.update(ENABLE_DEV_ROUTES="true", LEASE_SECONDS=str(LEASE_SECONDS), RUNTIME_GRACE_SECONDS="5")
        backend = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(PORT), "--log-level", "warning"],
            cwd=BACKEND_DIR, stdout=backend_log, stderr=subprocess.STDOUT, env=benv,
        )
        if not check(f"backend healthy on :{PORT}", wait_health()):
            return 1

        api = httpx.Client(timeout=15)

        print("3. Bootstrap dev identity + worker")
        boot = api.post(f"{BASE}/v1/auth/dev/bootstrap").json()
        access, worker_id, worker_token = boot["access_token"], boot["worker_id"], boot["worker_token"]
        api.headers.update({"Authorization": f"Bearer {access}"})
        wapi = httpx.Client(timeout=30, headers={"Authorization": f"Bearer {worker_token}"})
        check("bootstrap returned access + worker tokens", bool(access and worker_token))

        print("4. Register disposable repo as a project")
        proj = api.post(f"{BASE}/v1/projects", json={
            "display_name": "Demo repo", "worker_id": worker_id, "path_key": "demo"}).json()
        project_id = proj["id"]
        check("project created", bool(project_id), f"id={project_id}")

        print("5. Start worker (mock adapter, outbound-only)")
        wenv = dict(os.environ)
        repo_map = {"demo": str(DEMO_REPO), project_id: str(DEMO_REPO)}
        cmd_map = {k: {"unit-tests": ["python", "-m", "pytest", "-q"]} for k in ("demo", project_id)}
        wenv.update(
            BACKEND_URL=BASE, WORKER_TOKEN=worker_token, WORKER_ID=worker_id,
            CLAUDE_ADAPTER="mock", WORKSPACE_ROOTS=str(VAR),
            WORKER_PROJECTS=json.dumps(repo_map), WORKER_PROJECT_COMMANDS=json.dumps(cmd_map),
            WORKER_POLL_TIMEOUT_SECONDS="5", WORKER_HEARTBEAT_SECONDS="2",
        )
        worker = start_worker(wenv)
        time.sleep(2.0)
        check("worker process alive", worker.poll() is None)

        caps = ["read_repo", "edit_branch", "run_tests"]

        def submit(instruction: str, max_runtime: int = 60, crid: str | None = None) -> dict:
            r = api.post(f"{BASE}/v1/tasks", json={
                "client_request_id": crid or str(uuid.uuid4()), "project_id": project_id,
                "worker_id": worker_id, "task_type": "coding.request", "instruction": instruction,
                "requested_capabilities": caps, "max_runtime_seconds": max_runtime, "requires_review": True,
            })
            body = r.json()
            body["_status"] = r.status_code
            return body

        # --- A: successful coding task + F: SSE tail (one task serves both) ------
        print("6. Submit a successful coding task and tail its SSE stream")
        crid = str(uuid.uuid4())
        task = submit("Add a short note and run the unit tests.", crid=crid)
        task_id = task["id"]
        seen: list[str] = []
        try:
            with api.stream("GET", f"{BASE}/v1/tasks/{task_id}/events", params={"after": 0},
                            headers={"Accept": "text/event-stream"}, timeout=90) as r:
                for line in r.iter_lines():
                    if line.startswith("event:"):
                        seen.append(line.split(":", 1)[1].strip())
                        if seen[-1] in ("task.completed", "task.failed", "task.canceled"):
                            break
        except httpx.HTTPError as exc:
            seen.append(f"<stream error: {exc}>")
        detail = poll_terminal(api, task_id)
        res = detail.get("result") or {}
        tr = (res.get("test_results") or [{}])[0]
        check("task reached completed", detail.get("state") == "completed", f"state={detail.get('state')}")
        check("worker captured a real file change", "AI_TASK_NOTES.md" in (res.get("files_changed") or []),
              f"files_changed={res.get('files_changed')}")
        check("real test exit code recorded == 0", tr.get("exit_code") == 0, f"test_results={res.get('test_results')}")
        check("isolated per-attempt branch used", str(res.get("branch", "")).startswith("ai/task-"), f"branch={res.get('branch')}")
        check("no auto-commit / no auto-push", res.get("commit_created") is False and res.get("pushed") is False)
        types = [e["type"] for e in events(api, task_id)]
        check("lifecycle events present & ordered",
              types[:1] == ["task.created"] and "task.test_run.completed" in types and types[-1] == "task.completed",
              " -> ".join(types))
        check("F: SSE stayed open and delivered the lifecycle to completion",
              "task.claimed" in seen and seen[-1] == "task.completed", " -> ".join(seen))

        # --- J: real artifacts (Phase 3) ----------------------------------------
        print("6b. The diff and logs reach the phone as real artifacts")
        ar = api.get(f"{BASE}/v1/tasks/{task_id}/artifacts")
        arts = ar.json() if ar.status_code == 200 and isinstance(ar.json(), list) else []
        kinds = {a.get("kind") for a in arts}
        diff_meta = next((a for a in arts if a.get("kind") == "diff"), None)
        patch = ""
        if diff_meta:
            dr = api.get(f"{BASE}/v1/tasks/{task_id}/artifacts/{diff_meta['id']}")
            patch = dr.text if dr.status_code == 200 else ""
        ids = res.get("artifacts") or []
        check("J1: artifacts listed with a diff and a log", "diff" in kinds and "log" in kinds, f"kinds={sorted(kinds)}")
        check("J2: result.artifacts are the real ids (no placeholders)",
              bool(ids) and diff_meta is not None and diff_meta["id"] in ids
              and not any(str(i).startswith("diff-ref") for i in ids), f"artifacts={ids}")
        check("J3: downloaded diff contains the worker's edit",
              "AI_TASK_NOTES.md" in patch and "+# AI task" in patch, f"bytes={len(patch)}")
        check("J4: TaskDetail.artifacts matches the artifact list",
              {a["id"] for a in (get_detail(api, task_id).get("artifacts") or [])} == {a["id"] for a in arts} and bool(arts))

        # --- B: idempotency (JOB-01) ------------------------------------------
        print("7. Resubmit same client_request_id (idempotency)")
        dup = submit("Add a short note and run the unit tests.", crid=crid)
        check("same client_request_id => same task (JOB-01)", dup.get("id") == task_id and dup["_status"] == 200,
              f"status={dup['_status']} id={dup.get('id')}")

        # --- G: long-poll (nothing queued right now) ----------------------------
        print("8. Worker long-poll returns 204 only after `wait`")
        t0 = time.time()
        lp = wapi.get(f"{BASE}/v1/workers/next-task", params={"worker_id": worker_id, "wait": 1})
        elapsed = time.time() - t0
        check("G: next-task long-polls (204 after ~1s, not instantly)", lp.status_code == 204 and elapsed >= 0.8,
              f"status={lp.status_code} elapsed={elapsed:.2f}s")

        # --- C: truthful failure ------------------------------------------------
        print("9. Submit a failing task")
        tf = submit("Make this fail.")
        df = poll_terminal(api, tf["id"])
        check("failing task reported failed truthfully", df.get("state") == "failed", f"state={df.get('state')}")

        # --- E: false-success guard --------------------------------------------
        print("10. A worker `task.completed` EVENT must not finalize a running task")
        te = submit("Please hang for a while.", max_runtime=120)
        running = poll_until(api, te["id"], {"running"}, timeout=30)
        ev = wapi.post(f"{BASE}/v1/tasks/{te['id']}/events", json={"type": "task.completed", "payload": {}})
        after = get_detail(api, te["id"])
        check("E: completed event stored but state unchanged and result still null",
              running.get("state") == "running" and ev.status_code in (201, 409)
              and after.get("state") == "running" and after.get("result") is None,
              f"event={ev.status_code} state={after.get('state')} result={after.get('result')}")
        api.post(f"{BASE}/v1/tasks/{te['id']}/cancel")
        dc = poll_terminal(api, te["id"], timeout=30)
        check("D: explicitly cancelled task ends canceled (JOB-03)", dc.get("state") == "canceled", f"state={dc.get('state')}")

        # --- H: runtime cap propagates to the worker ----------------------------
        print("11. max_runtime_seconds=3 reaches the worker and is enforced")
        t0 = time.time()
        th = submit("Please hang for a while.", max_runtime=3)
        dh = poll_terminal(api, th["id"], timeout=45)
        elapsed = time.time() - t0
        check("H: hanging task canceled by the 3s cap (not the 1800s default)",
              dh.get("state") in ("canceled", "expired") and elapsed < 35,
              f"state={dh.get('state')} elapsed={elapsed:.1f}s")

        # --- L: git_commit granted -> branch-local commit (Phase 3 edit retention) --
        print("11b. With git_commit granted the worker commits on the per-attempt branch")
        tl = api.post(f"{BASE}/v1/tasks", json={
            "client_request_id": str(uuid.uuid4()), "project_id": project_id, "worker_id": worker_id,
            "task_type": "coding.request", "instruction": "Add a note and keep it on the branch.",
            "requested_capabilities": caps + ["git_commit"], "max_runtime_seconds": 60, "requires_review": True,
        }).json()
        dl = poll_terminal(api, tl["id"])
        rl = dl.get("result") or {}
        branch_name = f"ai/task-{tl['id']}-a1"
        branches = subprocess.run(["git", "branch", "--list", branch_name], cwd=DEMO_REPO,
                                  capture_output=True, text=True).stdout
        check("L: commit_created true, branch kept, still not pushed",
              dl.get("state") == "completed" and rl.get("commit_created") is True
              and rl.get("pushed") is False and branch_name in branches,
              f"state={dl.get('state')} commit_created={rl.get('commit_created')} branches={branches.strip()!r}")
        # and without git_commit (task A) the per-attempt branch must be gone
        gone = subprocess.run(["git", "branch", "--list", f"ai/task-{task_id}-a1"], cwd=DEMO_REPO,
                              capture_output=True, text=True).stdout.strip()
        check("L2: without git_commit the per-attempt branch is deleted after upload", gone == "", f"left={gone!r}")

        # --- I: crash recovery drill (JOB-02, live) -----------------------------
        print("12. Kill the worker mid-task; scheduler re-queues; restarted worker finishes attempt 2")
        ti = submit("Please hang for a while.", max_runtime=120)
        running = poll_until(api, ti["id"], {"running"}, timeout=30)
        stop(worker)
        worker = None
        requeued = poll_until(api, ti["id"], {"queued"}, timeout=LEASE_SECONDS * 6)
        check("I1: dead worker's task was re-queued by the scheduler",
              running.get("state") == "running" and requeued.get("state") == "queued",
              f"state={requeued.get('state')}")
        worker = start_worker(wenv, mock_mode="success")  # attempt 2 must succeed regardless of wording
        di = poll_terminal(api, ti["id"], timeout=90)
        claims = [e for e in events(api, ti["id"]) if e["type"] == "task.claimed"]
        res_i = di.get("result") or {}
        check("I2: attempt 2 completed on a fresh per-attempt branch",
              di.get("state") == "completed" and len(claims) >= 2
              and "AI_TASK_NOTES.md" in (res_i.get("files_changed") or []),
              f"state={di.get('state')} claims={len(claims)} branch={res_i.get('branch')}")

        api.close()
        wapi.close()
        return 0 if all(r[0] == PASS for r in results) else 1
    finally:
        stop(worker)
        stop(backend)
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
