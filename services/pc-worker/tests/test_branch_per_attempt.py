"""Branch per attempt + safe prepare: retries never collide, prepare failures are reported."""

from __future__ import annotations

import subprocess

import pytest

from tests.conftest import FAIL_CMD, SUCCESS_CMD, RepoInfo, build_executor
from tests.stub_backend import FakeBackend
from worker.config import Settings
from worker.execution.git_ops import GitOps
from worker.execution.workspace import WorkspaceManager
from worker.main import JobExecutor
from worker.models import ClaimedTask, ResultStatus

CAPS = ["read_repo", "edit_branch", "run_tests"]


def _branches(repo: str) -> set[str]:
    out = subprocess.run(
        ["git", "-C", repo, "branch", "--format=%(refname:short)"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return {line.strip() for line in out.splitlines() if line.strip()}


@pytest.mark.asyncio
async def test_second_attempt_of_same_task_prepares_and_completes(git_repo: RepoInfo) -> None:
    repo = str(git_repo.repo_path)
    backend = FakeBackend()
    task_id = backend.add_task(id="t-retry1", instruction="implement", granted_capabilities=CAPS)
    executor = build_executor(git_repo, backend, commands={"unit-tests": SUCCESS_CMD})

    first = await executor.execute(ClaimedTask.model_validate(backend._claimed(task_id)))
    assert first.status is ResultStatus.COMPLETED
    assert first.branch == "ai/task-retry1-a1"
    # edit_branch only (BUILD_SPEC §11): the edits are retained as the uploaded patch,
    # the per-attempt branch is deleted after upload, and no commit was created.
    assert "ai/task-retry1-a1" not in _branches(repo)
    assert first.commit_created is False
    assert backend.artifacts_of_kind(task_id, "diff")

    # Backend re-queues the same task id as attempt 2 (e.g. after a lost lease).
    backend.tasks[task_id]["attempt"] = 2
    second = await executor.execute(ClaimedTask.model_validate(backend._claimed(task_id)))
    assert second.status is ResultStatus.COMPLETED
    assert second.branch == "ai/task-retry1-a2"
    assert _branches(repo) == {"master"}
    assert GitOps().is_clean(repo)
    # Two distinct idempotency keys: one per attempt.
    assert len(backend.results) == 2


@pytest.mark.asyncio
async def test_failed_attempt_deletes_its_branch(git_repo: RepoInfo) -> None:
    repo = str(git_repo.repo_path)
    backend = FakeBackend()
    task_id = backend.add_task(id="t-fail1", instruction="implement", granted_capabilities=CAPS)
    executor = build_executor(git_repo, backend, commands={"unit-tests": FAIL_CMD})

    result = await executor.execute(ClaimedTask.model_validate(backend._claimed(task_id)))
    assert result.status is ResultStatus.FAILED
    assert "ai/task-fail1-a1" not in _branches(repo)
    assert GitOps().is_clean(repo)


@pytest.mark.asyncio
async def test_canceled_attempt_deletes_its_branch(git_repo: RepoInfo) -> None:
    repo = str(git_repo.repo_path)
    backend = FakeBackend()
    task_id = backend.add_task(
        id="t-cancel1",
        instruction="[mock:timeout] please hang",
        granted_capabilities=CAPS,
        max_runtime_seconds=1,
    )
    executor = build_executor(git_repo, backend, commands={"unit-tests": SUCCESS_CMD})

    result = await executor.execute(ClaimedTask.model_validate(backend._claimed(task_id)))
    assert result.status is ResultStatus.CANCELED
    assert "ai/task-cancel1-a1" not in _branches(repo)


@pytest.mark.asyncio
async def test_prepare_failure_is_submitted_as_failed(git_repo: RepoInfo) -> None:
    """A mapped project dir that is not a git repo: prepare() fails -> failed result POSTed."""
    not_a_repo = git_repo.root / "plain-dir"
    not_a_repo.mkdir()
    settings = Settings(
        backend_url="http://backend.test",
        worker_token="worker-token",
        worker_id="w-test",
        workspace_roots=[str(git_repo.root)],
        projects={"p-plain": str(not_a_repo)},
        project_commands={"p-plain": {"unit-tests": SUCCESS_CMD}},
        spool_dir=str(git_repo.root.parent / "spool"),
    )
    backend = FakeBackend()
    task_id = backend.add_task(
        instruction="implement", granted_capabilities=CAPS, project_id="p-plain", path_key="p-plain"
    )
    from tests.conftest import make_backend_client

    executor = JobExecutor(
        settings=settings,
        client=make_backend_client(backend),
        workspace_manager=WorkspaceManager(settings),
        cancel_poll_seconds=0.2,
    )

    result = await executor.execute(ClaimedTask.model_validate(backend._claimed(task_id)))

    assert result.status is ResultStatus.FAILED
    assert "workspace preparation failed" in (result.error or "")
    assert backend.results, "the failure was submitted via POST .../result"
    submitted = next(iter(backend.results.values()))
    assert submitted["status"] == "failed"
    assert backend.tasks[task_id]["state"] == "failed"
    assert backend.event_types(task_id) == ["task.failed"]  # no task.started was emitted


@pytest.mark.asyncio
async def test_prepare_failure_surfaces_in_run_loop(git_repo: RepoInfo) -> None:
    """Through Worker._dispatch too: an unmapped path_key becomes a submitted failed result."""
    import asyncio

    from tests.conftest import build_settings, make_backend_client
    from worker.main import Worker

    backend = FakeBackend()
    backend.add_task(
        instruction="implement",
        granted_capabilities=CAPS,
        project_id="p-unmapped",
        path_key="p-unmapped",
    )
    worker = Worker(build_settings(git_repo, {}), client=make_backend_client(backend))
    run_task = asyncio.ensure_future(worker.run())
    try:
        for _ in range(250):
            if backend.results:
                break
            await asyncio.sleep(0.02)
    finally:
        worker.stop()
        await asyncio.wait_for(run_task, timeout=5)
    submitted = next(iter(backend.results.values()))
    assert submitted["status"] == "failed"
    assert "p-unmapped" in submitted["error"]
