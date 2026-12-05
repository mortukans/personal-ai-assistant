"""Phase 3 (BUILD_SPEC §11): real diff + log artifacts reach the backend before the
result, ids in ``CodingResult.artifacts`` are the backend's, and edit retention is
capability-faithful (git_commit -> worker-identity commit + kept branch; otherwise the
patch artifact is the retained edit and the branch is deleted)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests.conftest import SUCCESS_CMD, RepoInfo, build_executor
from tests.stub_backend import FakeBackend
from worker.adapters.mock import MOCK_TEST_COMMAND_ID
from worker.execution.git_ops import GitOps
from worker.models import (
    ClaimedTask,
    CodingJob,
    CodingResult,
    EventType,
    ProjectPolicy,
    ResultStatus,
    WorkerEvent,
)

CAPS = ["read_repo", "edit_branch", "run_tests"]
CAPS_COMMIT = [*CAPS, "git_commit"]


def _git(repo: str, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", repo, *args], capture_output=True, text=True, check=True, encoding="utf-8"
    ).stdout


def _branches(repo: str) -> set[str]:
    out = _git(repo, "branch", "--format=%(refname:short)")
    return {line.strip() for line in out.splitlines() if line.strip()}


class EditingAgent:
    """Modifies a tracked file, adds an untracked one, runs the test command twice."""

    async def cancel(self) -> None:
        return None

    async def run(self, job: CodingJob, policy: ProjectPolicy, emit) -> CodingResult:
        job.workspace.write_text("app.py", "VALUE = 2\n")
        job.workspace.write_text("pkg/new_module.py", "def hello():\n    return 'hi'\n")
        await emit(WorkerEvent(EventType.MODIFYING, {"files": ["app.py", "pkg/new_module.py"]}))
        await job.workspace.run_command("unit-tests")
        await job.workspace.run_command("lint")
        return CodingResult(task_id=job.task_id, status=ResultStatus.COMPLETED, summary="edited")


# -- the diff artifact ---------------------------------------------------------


@pytest.mark.asyncio
async def test_diff_and_log_artifacts_uploaded_with_real_ids(git_repo: RepoInfo) -> None:
    backend = FakeBackend()
    task_id = backend.add_task(instruction="implement the change", granted_capabilities=CAPS)
    executor = build_executor(git_repo, backend, commands={"unit-tests": SUCCESS_CMD})

    result = await executor.execute(ClaimedTask.model_validate(backend._claimed(task_id)))

    assert result.status is ResultStatus.COMPLETED
    # The ids are exactly what the backend returned: the diff first, then the logs.
    diffs = backend.artifacts_of_kind(task_id, "diff")
    logs = backend.artifacts_of_kind(task_id, "log")
    assert len(diffs) == 1 and len(logs) == 1
    assert result.artifacts == [diffs[0]["id"], logs[0]["id"]]
    assert not any(a.startswith("diff-ref") for a in result.artifacts)
    submitted = next(iter(backend.results.values()))
    assert submitted["artifacts"] == result.artifacts

    # The diff is a real unified patch that includes the mock's (untracked) new file.
    patch = diffs[0]["data"].decode("utf-8")
    assert diffs[0]["name"] == "patch.diff"
    assert "diff --git a/AI_TASK_NOTES.md b/AI_TASK_NOTES.md" in patch
    assert "new file mode" in patch
    assert f"+# AI task {task_id}" in patch
    assert "+implement the change" in patch
    assert diffs[0]["size"] == len(diffs[0]["data"])

    # One log per executed command, named <command_id>.log, carrying the command's output.
    assert logs[0]["name"] == f"{MOCK_TEST_COMMAND_ID}.log"
    log_text = logs[0]["data"].decode("utf-8")
    assert f"command_id={MOCK_TEST_COMMAND_ID}" in log_text
    assert "exit_code=0" in log_text

    # Uploads happened BEFORE the result was submitted.
    assert backend.artifact_uploads and backend.result_submissions
    # task.diff.ready carries {artifact_id, files} and points at the uploaded diff.
    ready = backend.events_of(task_id, "task.diff.ready")
    assert len(ready) == 1
    assert ready[0]["payload"] == {"artifact_id": diffs[0]["id"], "files": result.files_changed}
    assert "AI_TASK_NOTES.md" in result.files_changed


@pytest.mark.asyncio
async def test_patch_covers_tracked_edits_and_untracked_files_and_applies(
    git_repo: RepoInfo, tmp_path: Path
) -> None:
    repo = str(git_repo.repo_path)
    backend = FakeBackend()
    task_id = backend.add_task(instruction="edit", granted_capabilities=CAPS)
    echo = [*SUCCESS_CMD[:-1], "print('lint ok')"]
    executor = build_executor(
        git_repo,
        backend,
        commands={"unit-tests": SUCCESS_CMD, "lint": echo},
        adapter_factory=EditingAgent,
    )

    result = await executor.execute(ClaimedTask.model_validate(backend._claimed(task_id)))

    assert result.status is ResultStatus.COMPLETED
    assert sorted(result.files_changed) == ["app.py", "pkg/new_module.py"]
    patch_bytes = backend.artifacts_of_kind(task_id, "diff")[0]["data"]
    patch = patch_bytes.decode("utf-8")
    assert "-VALUE = 1" in patch and "+VALUE = 2" in patch
    assert "diff --git a/pkg/new_module.py b/pkg/new_module.py" in patch
    assert "+def hello():" in patch

    # Re-applyable with `git apply` against the base commit (the branch is gone by now).
    patch_file = tmp_path / "patch.diff"
    patch_file.write_bytes(patch_bytes)
    _git(repo, "apply", "--check", str(patch_file))

    # Two commands -> two logs, in execution order, with their captured output.
    logs = backend.artifacts_of_kind(task_id, "log")
    assert [m["name"] for m in logs] == ["unit-tests.log", "lint.log"]
    assert "lint ok" in logs[1]["data"].decode("utf-8")
    diff_id = backend.artifacts_of_kind(task_id, "diff")[0]["id"]
    assert result.artifacts == [diff_id, logs[0]["id"], logs[1]["id"]]


@pytest.mark.asyncio
async def test_readonly_task_uploads_no_diff_but_logs(git_repo: RepoInfo) -> None:
    backend = FakeBackend()
    task_id = backend.add_task(
        instruction="analyze only", granted_capabilities=["read_repo", "run_tests"]
    )
    executor = build_executor(git_repo, backend, commands={"unit-tests": SUCCESS_CMD})

    result = await executor.execute(ClaimedTask.model_validate(backend._claimed(task_id)))

    assert result.files_changed == []
    assert backend.artifacts_of_kind(task_id, "diff") == []
    assert len(backend.artifacts_of_kind(task_id, "log")) == 1
    assert result.artifacts == [backend.artifacts_of_kind(task_id, "log")[0]["id"]]
    assert "task.diff.ready" not in backend.event_types(task_id)


@pytest.mark.asyncio
async def test_failed_task_still_uploads_evidence(git_repo: RepoInfo) -> None:
    """A failing test run still ships the patch + the failing command's log."""
    from tests.conftest import FAIL_CMD

    backend = FakeBackend()
    task_id = backend.add_task(instruction="[mock:failure] make this fail", granted_capabilities=CAPS)
    executor = build_executor(git_repo, backend, commands={"unit-tests": FAIL_CMD})

    result = await executor.execute(ClaimedTask.model_validate(backend._claimed(task_id)))

    assert result.status is ResultStatus.FAILED
    assert len(backend.artifacts_of_kind(task_id, "diff")) == 1
    log = backend.artifacts_of_kind(task_id, "log")[0]
    assert "exit_code=1" in log["data"].decode("utf-8")
    assert len(result.artifacts) == 2


# -- upload failure: never a fabricated id ----------------------------------------


@pytest.mark.asyncio
async def test_upload_failure_submits_result_without_artifact_and_notes_it(
    git_repo: RepoInfo,
) -> None:
    backend = FakeBackend()
    backend.fail_artifacts = True
    task_id = backend.add_task(instruction="implement the change", granted_capabilities=CAPS)
    executor = build_executor(
        git_repo, backend, commands={"unit-tests": SUCCESS_CMD}, max_retries=0
    )

    result = await executor.execute(ClaimedTask.model_validate(backend._claimed(task_id)))

    # Still completed and still submitted — with the artifacts omitted, not invented.
    assert result.status is ResultStatus.COMPLETED
    assert result.artifacts == []
    assert "AI_TASK_NOTES.md" in result.files_changed
    assert "patch.diff not uploaded" in (result.error or "")
    assert "unit-tests.log not uploaded" in (result.error or "")
    submitted = next(iter(backend.results.values()))
    assert submitted["artifacts"] == [] and submitted["status"] == "completed"
    # No diff reached the backend, so no task.diff.ready was claimed.
    assert "task.diff.ready" not in backend.event_types(task_id)
    assert "task.completed" in backend.event_types(task_id)


@pytest.mark.asyncio
async def test_transient_upload_failure_is_retried(git_repo: RepoInfo) -> None:
    backend = FakeBackend()
    backend.fail_artifact_times = 1  # first upload 503s, the retry succeeds
    task_id = backend.add_task(instruction="implement the change", granted_capabilities=CAPS)
    executor = build_executor(git_repo, backend, commands={"unit-tests": SUCCESS_CMD})

    result = await executor.execute(ClaimedTask.model_validate(backend._claimed(task_id)))

    assert len(result.artifacts) == 2
    assert result.error is None
    assert len(backend.artifact_uploads) == 3  # 1 failed + 2 successful


# -- edit retention (capability-faithful) -----------------------------------------


@pytest.mark.asyncio
async def test_git_commit_granted_commits_as_worker_and_keeps_branch(git_repo: RepoInfo) -> None:
    repo = str(git_repo.repo_path)
    base_head = GitOps().rev_parse_head(repo)
    backend = FakeBackend()
    task_id = backend.add_task(
        id="t-commit1", instruction="implement the change", granted_capabilities=CAPS_COMMIT
    )
    executor = build_executor(git_repo, backend, commands={"unit-tests": SUCCESS_CMD})

    result = await executor.execute(ClaimedTask.model_validate(backend._claimed(task_id)))

    assert result.status is ResultStatus.COMPLETED
    assert result.commit_created is True
    assert result.pushed is False
    branch = "ai/task-commit1-a1"
    assert result.branch == branch
    assert branch in _branches(repo)
    # Exactly one commit on top of base_head, authored by the worker identity.
    tip = _git(repo, "rev-parse", branch).strip()
    assert tip != base_head
    assert _git(repo, "rev-parse", f"{branch}~1").strip() == base_head
    log_line = _git(repo, "log", "-1", "--format=%an <%ae>|%s", branch).strip()
    assert log_line == f"Assistant Worker <worker@local>|ai: task {task_id} attempt 1"
    assert "AI_TASK_NOTES.md" in _git(repo, "show", "--name-only", "--format=", branch)
    # The commit never touched the main branch, nor global/repo identity config.
    assert GitOps().rev_parse_head(repo) == base_head
    assert GitOps().is_clean(repo)
    assert _git(repo, "config", "user.name").strip() == "Test Worker"
    # The patch artifact still shipped (diff first).
    assert backend.artifacts_of_kind(task_id, "diff")
    submitted = next(iter(backend.results.values()))
    assert submitted["commit_created"] is True


@pytest.mark.asyncio
async def test_without_git_commit_no_commit_and_branch_deleted(git_repo: RepoInfo) -> None:
    repo = str(git_repo.repo_path)
    backend = FakeBackend()
    task_id = backend.add_task(
        id="t-nocommit1", instruction="implement the change", granted_capabilities=CAPS
    )
    executor = build_executor(git_repo, backend, commands={"unit-tests": SUCCESS_CMD})

    result = await executor.execute(ClaimedTask.model_validate(backend._claimed(task_id)))

    assert result.status is ResultStatus.COMPLETED
    assert result.commit_created is False
    assert "ai/task-nocommit1-a1" not in _branches(repo)
    assert GitOps().is_clean(repo)
    # ...but the edits are preserved as the uploaded patch.
    assert backend.artifacts_of_kind(task_id, "diff")


@pytest.mark.asyncio
async def test_git_commit_granted_but_nothing_changed_creates_no_commit(
    git_repo: RepoInfo,
) -> None:
    repo = str(git_repo.repo_path)
    backend = FakeBackend()
    task_id = backend.add_task(
        id="t-ro-commit",
        instruction="analyze only",
        granted_capabilities=["read_repo", "run_tests", "git_commit"],  # no edit_branch
    )
    executor = build_executor(git_repo, backend, commands={"unit-tests": SUCCESS_CMD})

    result = await executor.execute(ClaimedTask.model_validate(backend._claimed(task_id)))

    assert result.files_changed == []
    assert result.commit_created is False
    assert "ai/task-ro-commit-a1" not in _branches(repo)


def test_gitops_commit_refuses_without_authorization(git_repo: RepoInfo) -> None:
    from worker.execution.git_ops import GitError

    with pytest.raises(GitError):
        GitOps().commit(str(git_repo.repo_path), "nope", authorized=False)
