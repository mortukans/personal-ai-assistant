"""JOB-02: an interrupted job leaves no half-applied destructive effect on the repo."""

from __future__ import annotations

import pytest

from tests.conftest import SUCCESS_CMD, RepoInfo, build_executor, build_settings
from tests.stub_backend import FakeBackend
from worker.execution.git_ops import GitOps
from worker.execution.workspace import WorkspaceManager
from worker.models import Capability, ClaimedTask, ProjectPolicy, ResultStatus


@pytest.mark.asyncio
async def test_timed_out_job_leaves_main_repo_untouched(git_repo: RepoInfo) -> None:
    git = GitOps()
    repo = str(git_repo.repo_path)
    head_before = git.rev_parse_head(repo)
    branch_before = git.current_branch(repo)

    backend = FakeBackend()
    task_id = backend.add_task(
        instruction="[mock:timeout] please timeout",  # drives mock timeout mode
        granted_capabilities=["read_repo", "edit_branch", "run_tests"],
        max_runtime_seconds=1,  # orchestrator cancels at the runtime cap
    )
    executor = build_executor(git_repo, backend, commands={"unit-tests": SUCCESS_CMD})
    claimed = ClaimedTask.model_validate(backend._claimed(task_id))

    result = await executor.execute(claimed)

    assert result.status is ResultStatus.CANCELED
    assert result.commit_created is False
    assert result.pushed is False
    # The main branch, its HEAD, and its working tree are exactly as before.
    assert git.rev_parse_head(repo) == head_before
    assert git.current_branch(repo) == branch_before
    assert git.is_clean(repo)
    assert "task.canceled" in backend.event_types(task_id)


@pytest.mark.asyncio
async def test_external_cancel_stops_job(git_repo: RepoInfo) -> None:
    """A backend-signalled cancel is honored (polled task state) with no destructive effect."""
    import asyncio

    git = GitOps()
    repo = str(git_repo.repo_path)
    head_before = git.rev_parse_head(repo)

    backend = FakeBackend()
    task_id = backend.add_task(
        instruction="[mock:timeout] long running please timeout",
        granted_capabilities=["read_repo", "edit_branch", "run_tests"],
        max_runtime_seconds=30,
    )
    executor = build_executor(git_repo, backend, commands={"unit-tests": SUCCESS_CMD})
    claimed = ClaimedTask.model_validate(backend._claimed(task_id))

    async def cancel_soon() -> None:
        await asyncio.sleep(0.3)
        backend.cancel_task(task_id)

    _, result = await asyncio.gather(cancel_soon(), executor.execute(claimed))

    assert result.status is ResultStatus.CANCELED
    assert git.rev_parse_head(repo) == head_before
    assert git.is_clean(repo)


def test_partial_edit_in_worktree_never_touches_main(git_repo: RepoInfo) -> None:
    """A partially edited worktree, then torn down, leaves main untouched (crash sim)."""
    git = GitOps()
    repo = str(git_repo.repo_path)
    head_before = git.rev_parse_head(repo)

    settings = build_settings(git_repo, {})
    wm = WorkspaceManager(settings)
    policy = ProjectPolicy(
        project_id=git_repo.path_key,
        path=repo,
        granted_capabilities=frozenset({Capability.READ_REPO, Capability.EDIT_BRANCH}),
        workspace_roots=(str(git_repo.root),),
    )
    ws = wm.prepare("t-crash", git_repo.path_key, git_repo.path_key, policy)
    # Half-apply a destructive-looking change in the isolated worktree, then "crash".
    ws.write_text("app.py", "VALUE = 999\n")
    ws.write_text("new_file.py", "print('partial')\n")
    wm.cleanup(ws)  # simulates teardown after interruption

    assert git.rev_parse_head(repo) == head_before
    assert git.is_clean(repo)
    assert (git_repo.repo_path / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"
    assert not (git_repo.repo_path / "new_file.py").exists()
