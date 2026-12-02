"""Mock adapter end-to-end: success / failure / timeout, driven through the stub backend.

Also exercises the full run loop (claim -> execute -> submit) with the fake backend.
"""

from __future__ import annotations

import asyncio

import pytest

from tests.conftest import (
    FAIL_CMD,
    SUCCESS_CMD,
    RepoInfo,
    build_executor,
    build_settings,
    make_backend_client,
)
from tests.stub_backend import FakeBackend
from worker.config import Settings
from worker.main import Worker
from worker.models import ClaimedTask, ResultStatus

# Exact event type strings that must appear for a successful edit job (contract enums).
SUCCESS_EVENTS = [
    "task.started",
    "task.analyzing",
    "task.modifying",
    "task.test_run.completed",
    "task.diff.ready",
    "task.completed",
]


@pytest.mark.asyncio
async def test_mock_success(git_repo: RepoInfo) -> None:
    backend = FakeBackend()
    task_id = backend.add_task(
        instruction="implement the trivial change",
        granted_capabilities=["read_repo", "edit_branch", "run_tests"],
    )
    executor = build_executor(git_repo, backend, commands={"unit-tests": SUCCESS_CMD})
    claimed = ClaimedTask.model_validate(backend._claimed(task_id))

    result = await executor.execute(claimed)

    assert result.status is ResultStatus.COMPLETED
    assert "AI_TASK_NOTES.md" in result.files_changed
    assert result.branch.startswith("ai/task-")
    assert result.test_results[0].exit_code == 0
    assert result.pushed is False and result.commit_created is False
    # Verified evidence, in order, uses the exact contract enum strings.
    assert backend.event_types(task_id) == SUCCESS_EVENTS
    # The result was persisted on the backend with status completed.
    submitted = next(iter(backend.results.values()))
    assert submitted["status"] == "completed"


@pytest.mark.asyncio
async def test_mock_failure(git_repo: RepoInfo) -> None:
    backend = FakeBackend()
    task_id = backend.add_task(
        instruction="this one should fail",
        granted_capabilities=["read_repo", "edit_branch", "run_tests"],
    )
    executor = build_executor(git_repo, backend, commands={"unit-tests": FAIL_CMD})
    claimed = ClaimedTask.model_validate(backend._claimed(task_id))

    result = await executor.execute(claimed)

    assert result.status is ResultStatus.FAILED
    assert result.error
    assert "task.failed" in backend.event_types(task_id)


@pytest.mark.asyncio
async def test_mock_timeout(git_repo: RepoInfo) -> None:
    backend = FakeBackend()
    task_id = backend.add_task(
        instruction="please timeout now",
        granted_capabilities=["read_repo", "edit_branch", "run_tests"],
        max_runtime_seconds=1,
    )
    executor = build_executor(git_repo, backend, commands={"unit-tests": SUCCESS_CMD})
    claimed = ClaimedTask.model_validate(backend._claimed(task_id))

    result = await asyncio.wait_for(executor.execute(claimed), timeout=10)

    assert result.status is ResultStatus.CANCELED
    assert "task.canceled" in backend.event_types(task_id)


@pytest.mark.asyncio
async def test_run_loop_claims_and_submits(git_repo: RepoInfo) -> None:
    backend = FakeBackend()
    backend.add_task(
        instruction="implement the trivial change",
        granted_capabilities=["read_repo", "edit_branch", "run_tests"],
    )
    settings: Settings = build_settings(git_repo, {"unit-tests": SUCCESS_CMD})
    worker = Worker(settings, client=make_backend_client(backend))

    run_task = asyncio.ensure_future(worker.run())
    try:
        for _ in range(250):
            if backend.results:
                break
            await asyncio.sleep(0.02)
    finally:
        worker.stop()
        await asyncio.wait_for(run_task, timeout=5)

    assert backend.results, "the run loop claimed the task and submitted a result"
    assert backend.heartbeats >= 1
    submitted = next(iter(backend.results.values()))
    assert submitted["status"] == "completed"
