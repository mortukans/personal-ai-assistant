"""CODE-03: git push is never performed without a granted capability + fresh approval."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from tests.conftest import SUCCESS_CMD, RepoInfo, build_executor
from tests.stub_backend import FakeBackend
from worker.execution.git_ops import GitError, GitOps
from worker.main import approval_is_fresh
from worker.models import Approval, ClaimedTask
from worker.security.allowlist import GitAllowlist, GitCommandNotAllowed


def _iso(dt: datetime) -> str:
    return dt.isoformat().replace("+00:00", "Z")


# -- allowlist layer ---------------------------------------------------------


def test_allowlist_refuses_push_by_default() -> None:
    allow = GitAllowlist()
    shape = ["-C", "/repo", "push", "origin", "HEAD:refs/heads/ai/task-x-a1"]
    with pytest.raises(GitCommandNotAllowed):
        allow.validate(shape)
    # Authorized flag is required to permit it.
    assert allow.validate(shape, authorized=True) == shape


@pytest.mark.parametrize(
    "argv",
    [
        ["-C", "/repo", "push", "origin", "ai/task-x"],  # bare branch, not HEAD:refs/heads/
        ["-C", "/repo", "push", "upstream", "HEAD:refs/heads/ai/task-x"],  # other remote
        ["-C", "/repo", "push", "--force", "origin", "HEAD:refs/heads/ai/task-x"],  # force
        ["-C", "/repo", "push", "origin", "HEAD:refs/heads/ai/task-x", "--tags"],  # extras
        ["-C", "/repo", "push", "origin", "HEAD:refs/heads/../main"],  # path tricks
        ["-C", "/repo", "push", "origin", "HEAD:refs/heads/-x"],  # leading dash
        ["-C", "/repo", "push", "origin", "+HEAD:refs/heads/ai/task-x"],  # forced refspec
        ["-C", "/repo", "-c", "x=y", "push", "origin", "HEAD:refs/heads/ai/task-x"],  # -c
        ["push", "origin", "HEAD:refs/heads/ai/task-x", "HEAD:refs/heads/other"],  # two refspecs
    ],
)
def test_allowlist_push_accepts_exactly_one_shape(argv: list[str]) -> None:
    """Even WITH authorization, only `-C <wt> push origin HEAD:refs/heads/<branch>` runs."""
    with pytest.raises(GitCommandNotAllowed):
        GitAllowlist().validate(argv, authorized=True)


def test_gitops_push_requires_authorization(git_repo: RepoInfo) -> None:
    git = GitOps()
    # The allowlist itself refuses ``push`` unless explicitly authorized.
    with pytest.raises((GitError, GitCommandNotAllowed)):
        git.push_branch(str(git_repo.repo_path), "ai/task-x", authorized=False)
    assert not hasattr(git, "push")  # the free-form push is gone (BUILD_SPEC §13)


# -- approval freshness ------------------------------------------------------


def test_approval_freshness_rules() -> None:
    now = datetime.now(UTC)
    fresh = Approval(
        id="a", task_id="t", decision="approved", expires_at=_iso(now + timedelta(minutes=5))
    )
    expired = Approval(
        id="a", task_id="t", decision="approved", expires_at=_iso(now - timedelta(minutes=1))
    )
    rejected = Approval(id="a", task_id="t", decision="rejected")
    assert approval_is_fresh(fresh, now)
    assert not approval_is_fresh(expired, now)  # deny on expiry
    assert not approval_is_fresh(rejected, now)
    assert not approval_is_fresh(None, now)


# -- end-to-end: push withheld without approval ------------------------------


@pytest.mark.asyncio
async def test_push_withheld_without_approval(git_repo: RepoInfo) -> None:
    backend = FakeBackend()
    task_id = backend.add_task(
        instruction="make a change",
        granted_capabilities=["read_repo", "edit_branch", "run_tests", "git_push"],
        pending_approval=None,  # no approval signalled
    )
    executor = build_executor(git_repo, backend, commands={"unit-tests": SUCCESS_CMD})
    claimed = ClaimedTask.model_validate(backend._claimed(task_id))

    result = await executor.execute(claimed)

    # The push capability was granted but no fresh approval exists -> push withheld.
    assert result.pushed is False
    assert result.commit_created is False
    # And the branch stays local: the submitted result never claims a push.
    assert backend.results, "a result was submitted"
    submitted = next(iter(backend.results.values()))
    assert submitted["pushed"] is False
