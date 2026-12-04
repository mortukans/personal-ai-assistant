"""Result spool (BUILD_SPEC §11): an undeliverable result is spooled locally and
re-submitted with the same Idempotency-Key; the worktree is cleaned up only after a 2xx
or a spool write."""

from __future__ import annotations

import asyncio
import json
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
from worker.config import load_settings
from worker.execution.git_ops import GitOps
from worker.main import Worker
from worker.models import ClaimedTask, CodingResult, ResultStatus
from worker.spool import ResultSpool, resubmit_spooled

CAPS = ["read_repo", "edit_branch", "run_tests"]


def _spool_files(spool: ResultSpool) -> list[Path]:
    return sorted(spool.directory.glob("*.json")) if spool.directory.is_dir() else []


@pytest.mark.asyncio
async def test_result_spooled_when_submit_fails_then_redelivered(git_repo: RepoInfo) -> None:
    repo = str(git_repo.repo_path)
    backend = FakeBackend()
    backend.fail_result_times = 50  # the backend is down for every retry
    task_id = backend.add_task(id="t-spool1", instruction="implement", granted_capabilities=CAPS)
    executor = build_executor(
        git_repo, backend, commands={"unit-tests": SUCCESS_CMD}, max_retries=1
    )
    spool = executor.spool
    assert spool is not None

    result = await executor.execute(ClaimedTask.model_validate(backend._claimed(task_id)))

    # Submitted twice (1 try + 1 retry), nothing recorded, result spooled, worktree gone.
    assert result.status is ResultStatus.COMPLETED
    assert backend.result_submissions == ["result-t-spool1-1", "result-t-spool1-1"]
    assert backend.results == {}
    files = _spool_files(spool)
    assert [p.name for p in files] == ["t-spool1-a1.json"]
    data = json.loads(files[0].read_text(encoding="utf-8"))
    assert data["idempotency_key"] == "result-t-spool1-1"
    assert data["task_id"] == task_id and data["attempt"] == 1
    assert data["result"]["status"] == "completed"
    assert data["result"]["artifacts"] == result.artifacts  # the uploads did land
    assert GitOps().is_clean(repo)

    # Backend recovers: the spool is drained under the SAME key and the file deleted.
    backend.fail_result_times = 0
    cleared = await resubmit_spooled(spool, executor.client)
    assert cleared == 1
    assert _spool_files(spool) == []
    assert list(backend.results) == ["result-t-spool1-1"]
    assert backend.results["result-t-spool1-1"]["status"] == "completed"
    assert backend.tasks[task_id]["state"] == "completed"


@pytest.mark.asyncio
async def test_run_loop_drains_spool_at_startup(git_repo: RepoInfo) -> None:
    backend = FakeBackend()
    task_id = backend.add_task(id="t-spool2", instruction="x", granted_capabilities=CAPS)
    backend.queue.clear()  # nothing to claim; only the spooled result should be delivered
    settings = build_settings(git_repo, {"unit-tests": SUCCESS_CMD})
    spool = ResultSpool(settings.spool_dir)
    spool.write(
        task_id,
        3,
        CodingResult(task_id=task_id, status=ResultStatus.FAILED, error="spooled earlier"),
        "result-t-spool2-3",
    )
    assert [p.name for p in _spool_files(spool)] == ["t-spool2-a3.json"]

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

    assert list(backend.results) == ["result-t-spool2-3"]
    assert backend.results["result-t-spool2-3"]["error"] == "spooled earlier"
    assert _spool_files(spool) == []


@pytest.mark.asyncio
async def test_spooled_result_dropped_when_task_is_finalized_or_gone(tmp_path: Path) -> None:
    backend = FakeBackend()
    task_id = backend.add_task(id="t-spool3")
    spool = ResultSpool(tmp_path / "spool")
    spool.write(task_id, 1, CodingResult(task_id=task_id, status=ResultStatus.COMPLETED), "k1")
    spool.write("t-missing", 1, CodingResult(task_id="t-missing", status=ResultStatus.FAILED), "k2")
    client = make_backend_client(backend, max_retries=0)

    # Unknown task -> 404 from the stub: dropped. 409 (already finalized): dropped.
    assert await resubmit_spooled(spool, client) == 2
    assert _spool_files(spool) == []
    assert list(backend.results) == ["k1"]  # the real task's result landed normally
    spool.write(task_id, 1, CodingResult(task_id=task_id, status=ResultStatus.COMPLETED), "k1b")
    backend.force_result_status = 409
    assert await resubmit_spooled(spool, client) == 1
    assert _spool_files(spool) == []

    # A still-failing backend (503) keeps the file for the next iteration.
    spool.write(task_id, 2, CodingResult(task_id=task_id, status=ResultStatus.COMPLETED), "k3")
    backend.force_result_status = 503
    assert await resubmit_spooled(spool, client) == 0
    assert [p.name for p in _spool_files(spool)] == ["t-spool3-a2.json"]
    await client.aclose()


@pytest.mark.asyncio
async def test_not_found_or_conflict_on_submit_is_not_spooled(git_repo: RepoInfo) -> None:
    """409/404 mean the backend will never take this result: nothing to keep."""
    backend = FakeBackend()
    backend.force_result_status = 409
    task_id = backend.add_task(id="t-spool4", instruction="implement", granted_capabilities=CAPS)
    executor = build_executor(
        git_repo, backend, commands={"unit-tests": SUCCESS_CMD}, max_retries=0
    )

    result = await executor.execute(ClaimedTask.model_validate(backend._claimed(task_id)))

    assert result.status is ResultStatus.COMPLETED
    assert executor.spool is not None and _spool_files(executor.spool) == []


def test_spool_dir_setting(tmp_path: Path) -> None:
    custom = load_settings(environ={"WORKER_SPOOL_DIR": str(tmp_path / "s")}, dotenv_path=None)
    assert custom.spool_dir == str(tmp_path / "s")
    default = load_settings(environ={}, dotenv_path=None)
    assert Path(default.spool_dir).parts[-2:] == ("var", "spool")
    assert Path(default.spool_dir).parent.parent.name == "pc-worker"


def test_spool_skips_unreadable_files(tmp_path: Path) -> None:
    spool = ResultSpool(tmp_path / "spool")
    spool.write("t-ok", 1, CodingResult(task_id="t-ok", status=ResultStatus.COMPLETED), "k")
    (spool.directory / "garbage.json").write_text("{not json", encoding="utf-8")
    entries = spool.entries()
    assert [e.task_id for e in entries] == ["t-ok"]
    assert entries[0].idempotency_key == "k"
