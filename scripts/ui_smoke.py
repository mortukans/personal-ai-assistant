"""Run the iPhone UI journey (apps/apple/UITests) against a real local backend and worker.

macOS only: needs Xcode and XcodeGen, plus both services installed in this Python
(``pip install -e services/backend[dev] -e services/pc-worker[dev]``). Uses the mock adapter
and a throwaway database, repository and simulator; no accounts, nothing leaves the machine.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND, WORKER, APPLE = ROOT / "services/backend", ROOT / "services/pc-worker", ROOT / "apps/apple"
BASE = "http://127.0.0.1:8077"  # the app's built-in default is localhost:8077


def out(*cmd: str, **kw) -> str:
    return subprocess.run(cmd, check=True, capture_output=True, text=True, **kw).stdout


def healthy() -> bool:
    try:
        return urllib.request.urlopen(f"{BASE}/health", timeout=2).status == 200
    except OSError:
        return False


def new_simulator() -> str:
    runtimes = json.loads(out("xcrun", "simctl", "list", "runtimes", "-j"))["runtimes"]
    ios = [r for r in runtimes if r.get("isAvailable") and r.get("platform") == "iOS"]
    ios.sort(key=lambda r: [int(p) for p in r["version"].split(".")])
    phones = [d["identifier"] for d in ios[-1]["supportedDeviceTypes"] if d["productFamily"] == "iPhone"]
    wanted = os.environ.get("UI_DEVICE", "iPhone-17")
    device = next((p for p in phones if p.endswith(wanted)), phones[-1])
    print("simulator:", device, ios[-1]["version"], flush=True)
    return out("xcrun", "simctl", "create", f"assistant-ui-{os.getpid()}", device, ios[-1]["identifier"]).strip()


def main() -> int:
    if healthy():
        print("Something already answers on :8077; refusing to touch a real backend.")
        return 1
    results = ROOT / "var" / "ui"
    results.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="assistant-ui-"))
    env = dict(os.environ, DB_PATH=str(tmp / "app.db"), BLOB_DIR=str(tmp / "blobs"))
    repo, origin = tmp / "code" / "demo", tmp / "origin.git"
    repo.mkdir(parents=True)
    (repo / "test_demo.py").write_text("def test_math():\n    assert 1 + 1 == 2\n")
    for args in (["init", "-q", "-b", "main"], ["config", "user.email", "ci@example.invalid"],
                 ["config", "user.name", "ci"], ["add", "-A"], ["commit", "-q", "-m", "seed"],
                 ["init", "-q", "--bare", str(origin)], ["remote", "add", "origin", str(origin)]):
        subprocess.run(["git", *args], cwd=repo, check=True)

    def code(*extra: str) -> str:
        text = out(sys.executable, "-m", "app.cli", "pair-code", *extra, cwd=BACKEND, env=env)
        return re.search(r"(?:code|challenge): (\S+)", text).group(1)

    procs: list[subprocess.Popen] = []
    sim = ""
    try:
        with open(results / "backend.log", "w") as blog, open(results / "worker.log", "w") as wlog:
            procs.append(subprocess.Popen([sys.executable, "-m", "app", "--port", "8077"], cwd=BACKEND,
                                          env=env, stdout=blog, stderr=subprocess.STDOUT))
            deadline = time.time() + 60
            while not healthy():
                if time.time() > deadline:
                    print("backend did not start")
                    return 1
                time.sleep(0.5)
            env_file = tmp / "worker.env"
            subprocess.run([sys.executable, "-m", "worker.pair", code("--worker"), "--backend", BASE,
                            "--write-env", str(env_file)], cwd=WORKER, env=env, check=True)
            wenv = dict(env, BACKEND_URL=BASE, CLAUDE_ADAPTER="mock", WORKSPACE_ROOTS=str(tmp),
                        WORKER_PROJECTS=json.dumps({"demo": str(repo)}),
                        WORKER_PROJECT_COMMANDS=json.dumps(
                            {"demo": {"unit-tests": ["python", "-m", "pytest", "-q"]}}),
                        WORKER_HEARTBEAT_SECONDS="2", WORKER_POLL_TIMEOUT_SECONDS="5")
            wenv.update(line.split("=", 1) for line in env_file.read_text().splitlines() if "=" in line)
            procs.append(subprocess.Popen([sys.executable, "-m", "worker.main"], cwd=WORKER,
                                          env=wenv, stdout=wlog, stderr=subprocess.STDOUT))

            sim = new_simulator()
            subprocess.run(["xcrun", "simctl", "bootstatus", sim, "-b"], check=True, stdout=subprocess.DEVNULL)
            subprocess.run(["xcodegen", "generate"], cwd=APPLE, check=True)
            common = ["-project", "Assistant.xcodeproj", "-scheme", "AssistantUITests",
                      "-destination", f"id={sim}", "-derivedDataPath", str(tmp / "dd"),
                      "CODE_SIGN_IDENTITY=-", "CODE_SIGN_STYLE=Manual"]
            subprocess.run(["xcodebuild", "build-for-testing", "-quiet", *common], cwd=APPLE, check=True)
            bundle = tmp / "ui.xcresult"
            test = subprocess.run(["xcodebuild", "test-without-building", "-resultBundlePath", str(bundle), *common],
                                  cwd=APPLE, env=dict(os.environ, TEST_RUNNER_PAIR_CODE=code()))
            subprocess.run(["xcrun", "xcresulttool", "export", "attachments", "--path", str(bundle),
                            "--output-path", str(results / "shots")])
            return test.returncode
    finally:
        for p in procs:
            p.terminate()
        if sim:
            subprocess.run(["xcrun", "simctl", "delete", sim])


if __name__ == "__main__":
    raise SystemExit(main())
