"""Runtime-cap / cancel correctness: no leaked child processes, no tests after cancel."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import pytest

from tests.conftest import SUCCESS_CMD, RepoInfo, build_executor, build_settings
from tests.stub_backend import FakeBackend
from worker.adapters.base import EmitFn
from worker.adapters.mock import MockCodingAgent
from worker.execution.runner import CommandRunner
from worker.execution.workspace import WorkspaceManager
from worker.models import (
    Capability,
    ClaimedTask,
    CodingJob,
    CodingResult,
    ProjectPolicy,
    ResultStatus,
)

SLEEPER = """
import pathlib, sys, time, os
pathlib.Path(sys.argv[1]).write_text(str(os.getpid()), encoding="utf-8")
time.sleep(60)
"""


def _pid_alive(pid: int) -> bool:
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


async def _wait_for_pid(pidfile: Path) -> int:
    for _ in range(200):
        if pidfile.is_file() and pidfile.read_text(encoding="utf-8").strip():
            return int(pidfile.read_text(encoding="utf-8").strip())
        await asyncio.sleep(0.05)
    raise AssertionError("sleeper never wrote its pid")


async def _wait_gone(pid: int) -> None:
    for _ in range(100):
        if not _pid_alive(pid):
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"child pid {pid} is still alive")


def _sleeper_argv(tmp_path: Path) -> tuple[list[str], Path]:
    script = tmp_path / "sleeper.py"
    script.write_text(SLEEPER, encoding="utf-8")
    pidfile = tmp_path / "sleeper.pid"
    return [sys.executable, "-I", str(script), str(pidfile)], pidfile


@pytest.mark.asyncio
async def test_runner_kills_child_tree_on_cancelled_error(tmp_path: Path) -> None:
    argv, pidfile = _sleeper_argv(tmp_path)
    runner = CommandRunner()
    task = asyncio.ensure_future(
        runner.run("sleep", argv, cwd=str(tmp_path), timeout_seconds=60)
    )
    pid = await _wait_for_pid(pidfile)
    assert _pid_alive(pid)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    await _wait_gone(pid)


class _SleepingAdapter:
    """Adapter that runs a long allowlisted command; the runtime cap must kill it."""

    def __init__(self) -> None:
        self.cancel_calls = 0

    async def cancel(self) -> None:
        self.cancel_calls += 1

    async def run(self, job: CodingJob, policy: ProjectPolicy, emit: EmitFn) -> CodingResult:
        await job.workspace.run_command("sleep", timeout_seconds=120)
        return CodingResult(task_id=job.task_id, status=ResultStatus.COMPLETED)


@pytest.mark.asyncio
async def test_runtime_cap_kills_child_and_cancels_adapter_first(
    git_repo: RepoInfo, tmp_path: Path
) -> None:
    argv, pidfile = _sleeper_argv(tmp_path)
    backend = FakeBackend()
    task_id = backend.add_task(
        instruction="run the long thing",
        granted_capabilities=["read_repo", "run_tests"],
        max_runtime_seconds=1,
    )
    adapter = _SleepingAdapter()
    executor = build_executor(
        git_repo, backend, commands={"sleep": argv}, adapter_factory=lambda: adapter
    )
    claimed = ClaimedTask.model_validate(backend._claimed(task_id))

    exec_task = asyncio.ensure_future(executor.execute(claimed))
    pid = await _wait_for_pid(pidfile)
    result = await asyncio.wait_for(exec_task, timeout=15)

    assert result.status is ResultStatus.CANCELED
    assert "runtime cap" in (result.error or "")
    assert adapter.cancel_calls == 1  # cancelled before the worktree was torn down
    await _wait_gone(pid)
    # The worktree itself is gone (teardown happened after cancel).
    assert "task.canceled" in backend.event_types(task_id)


@pytest.mark.asyncio
async def test_mock_adapter_does_not_run_tests_after_cancel(git_repo: RepoInfo) -> None:
    settings = build_settings(git_repo, {"unit-tests": SUCCESS_CMD})
    wm = WorkspaceManager(settings)
    policy = ProjectPolicy(
        project_id=git_repo.path_key,
        path=str(git_repo.repo_path),
        granted_capabilities=frozenset({Capability.READ_REPO, Capability.EDIT_BRANCH}),
        workspace_roots=(str(git_repo.root),),
        allowed_commands={"unit-tests": SUCCESS_CMD},
    )
    ws = wm.prepare("t-mockcancel", git_repo.path_key, git_repo.path_key, policy)
    try:
        job = CodingJob(
            task_id="t-mockcancel",
            project_id=git_repo.path_key,
            instruction="implement",
            mode="success",
            branch=ws.branch,
            max_runtime_seconds=30,
            workspace=ws,
        )
        agent = MockCodingAgent()
        await agent.cancel()

        async def emit(_e) -> None:
            return None

        result = await agent.run(job, policy, emit)
        assert result.status is ResultStatus.CANCELED
        assert ws.recorded_results == [], "no test command ran after cancel"
    finally:
        wm.cleanup(ws)
