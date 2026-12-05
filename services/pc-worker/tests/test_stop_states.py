"""Phase 2 stop signals: backend `failed`, local kill switch, heartbeat loss, requires_review."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from tests.conftest import (
    SUCCESS_CMD,
    RepoInfo,
    build_executor,
    build_settings,
    make_backend_client,
)
from tests.stub_backend import FakeBackend
from worker.main import Worker
from worker.models import ClaimedTask, ResultStatus
from worker.security.killswitch import KillSwitch

CAPS = ["read_repo", "edit_branch", "run_tests"]


@pytest.mark.asyncio
async def test_backend_failed_state_stops_job(git_repo: RepoInfo) -> None:
    """A rejection flips the task to `failed`; the worker must treat that as stop."""
    backend = FakeBackend()
    task_id = backend.add_task(
        instruction="[mock:timeout] long running please hang", granted_capabilities=CAPS, max_runtime_seconds=30
    )
    executor = build_executor(git_repo, backend, commands={"unit-tests": SUCCESS_CMD})
    claimed = ClaimedTask.model_validate(backend._claimed(task_id))

    async def reject_soon() -> None:
        await asyncio.sleep(0.3)
        backend.set_state(task_id, "failed")

    _, result = await asyncio.wait_for(
        asyncio.gather(reject_soon(), executor.execute(claimed)), timeout=10
    )
    assert result.status is ResultStatus.CANCELED
    assert "failed" in (result.error or "")


@pytest.mark.asyncio
async def test_expired_state_stops_job(git_repo: RepoInfo) -> None:
    backend = FakeBackend()
    task_id = backend.add_task(
        instruction="[mock:timeout] please hang", granted_capabilities=CAPS, max_runtime_seconds=30
    )
    executor = build_executor(git_repo, backend, commands={"unit-tests": SUCCESS_CMD})
    claimed = ClaimedTask.model_validate(backend._claimed(task_id))

    async def expire_soon() -> None:
        await asyncio.sleep(0.3)
        backend.set_state(task_id, "expired")

    _, result = await asyncio.wait_for(
        asyncio.gather(expire_soon(), executor.execute(claimed)), timeout=10
    )
    assert result.status is ResultStatus.CANCELED


@pytest.mark.asyncio
async def test_killswitch_engaged_mid_run_cancels(git_repo: RepoInfo, tmp_path: Path) -> None:
    backend = FakeBackend()
    task_id = backend.add_task(
        instruction="[mock:timeout] please hang", granted_capabilities=CAPS, max_runtime_seconds=30
    )
    executor = build_executor(git_repo, backend, commands={"unit-tests": SUCCESS_CMD})
    stop_file = tmp_path / "STOP"
    executor.killswitch = KillSwitch(file_path=str(stop_file))
    claimed = ClaimedTask.model_validate(backend._claimed(task_id))

    async def engage_soon() -> None:
        await asyncio.sleep(0.3)
        stop_file.write_text("stop", encoding="utf-8")

    _, result = await asyncio.wait_for(
        asyncio.gather(engage_soon(), executor.execute(claimed)), timeout=10
    )
    assert result.status is ResultStatus.CANCELED
    assert "kill switch" in (result.error or "")
    # The backend never said stop; the local switch alone did it.
    assert backend.tasks[task_id]["state"] == "canceled"  # set by the submitted result
    assert "task.canceled" in backend.event_types(task_id)


@pytest.mark.asyncio
async def test_heartbeat_failures_cancel_running_job(git_repo: RepoInfo) -> None:
    """After N consecutive heartbeat failures the running job is canceled (lease lost)."""
    backend = FakeBackend()
    backend.fail_heartbeats = True
    backend.add_task(instruction="[mock:timeout] please hang", granted_capabilities=CAPS, max_runtime_seconds=60)
    settings = build_settings(git_repo, {"unit-tests": SUCCESS_CMD})
    settings.heartbeat_seconds = 1
    settings.heartbeat_failures_to_cancel = 3
    settings.http_retries = 0
    worker = Worker(settings, client=make_backend_client(backend))
    worker.executor.cancel_poll_seconds = 0.2

    run_task = asyncio.ensure_future(worker.run())
    try:
        # ~3 s of heartbeat failures + git worktree setup/teardown on Windows is ~10 s
        # on an idle machine; give a loaded CI box room (this asserts behaviour, not speed).
        for _ in range(1500):  # up to 30 s
            if backend.results:
                break
            await asyncio.sleep(0.02)
    finally:
        worker.stop()
        await asyncio.wait_for(run_task, timeout=5)

    assert backend.results, "the job was canceled and a result submitted"
    submitted = next(iter(backend.results.values()))
    assert submitted["status"] == "canceled"
    assert "heartbeat" in (submitted.get("error") or "")
    assert worker.heartbeat_failures >= 3


@pytest.mark.asyncio
async def test_requires_review_from_claim(git_repo: RepoInfo) -> None:
    backend = FakeBackend()
    task_id = backend.add_task(
        instruction="implement the change", granted_capabilities=CAPS, requires_review=False
    )
    executor = build_executor(git_repo, backend, commands={"unit-tests": SUCCESS_CMD})
    claimed = ClaimedTask.model_validate(backend._claimed(task_id))
    assert claimed.requires_review is False

    result = await executor.execute(claimed)

    assert result.status is ResultStatus.COMPLETED
    assert result.review_required is False
    submitted = next(iter(backend.results.values()))
    assert submitted["review_required"] is False


def test_claimed_task_defaults_when_fields_absent() -> None:
    claimed = ClaimedTask.model_validate(
        {"id": "t-1", "task_type": "coding.request", "state": "claimed"}
    )
    assert claimed.max_runtime_seconds == 1800
    assert claimed.requires_review is True
    assert claimed.attempt == 1
