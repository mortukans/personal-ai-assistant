"""CODE-05: a read-only analysis task makes no file modifications."""

from __future__ import annotations

import pytest

from tests.conftest import SUCCESS_CMD, RepoInfo, build_executor, build_settings
from tests.stub_backend import FakeBackend
from worker.execution.workspace import WorkspaceError, WorkspaceManager
from worker.models import Capability, ClaimedTask, ProjectPolicy, ResultStatus


@pytest.mark.asyncio
async def test_readonly_task_makes_no_modifications(git_repo: RepoInfo) -> None:
    backend = FakeBackend()
    task_id = backend.add_task(
        instruction="analyze the repository and summarize",
        granted_capabilities=["read_repo", "run_tests"],  # NO edit_branch
    )
    executor = build_executor(git_repo, backend, commands={"unit-tests": SUCCESS_CMD})
    claimed = ClaimedTask.model_validate(backend._claimed(task_id))

    result = await executor.execute(claimed)

    assert result.status is ResultStatus.COMPLETED
    assert result.files_changed == []
    assert "task.modifying" not in backend.event_types(task_id)
    assert "task.diff.ready" not in backend.event_types(task_id)


def test_write_refused_without_edit_capability(git_repo: RepoInfo) -> None:
    """The workspace itself refuses writes when edit_branch is not granted."""
    settings = build_settings(git_repo, {})
    wm = WorkspaceManager(settings)
    policy = ProjectPolicy(
        project_id=git_repo.path_key,
        path=str(git_repo.repo_path),
        granted_capabilities=frozenset({Capability.READ_REPO}),
        workspace_roots=(str(git_repo.root),),
    )
    ws = wm.prepare("t-ro", git_repo.path_key, git_repo.path_key, policy)
    try:
        with pytest.raises(WorkspaceError):
            ws.write_text("app.py", "VALUE = 2\n")
        assert ws.capture_diff().changed_files == []
    finally:
        wm.cleanup(ws)
