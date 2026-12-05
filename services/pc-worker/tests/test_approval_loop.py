"""The git_push approval loop (BUILD_SPEC §13), end to end against the stub backend.

approved + matching hash -> a real push into a bare ``origin`` and ``pushed: true``
(evidence: the remote-tracking ref moved); hash mismatch -> no push; rejected ->
completed, no push, note; expired -> note; task failed while waiting -> no result
posted; no origin / no commit -> no approval requested; the wait is outside the cap.
"""

from __future__ import annotations

import asyncio
import hashlib
import subprocess

import pytest

from tests.conftest import SUCCESS_CMD, RepoInfo, build_executor, remote_branch_sha
from tests.stub_backend import FakeBackend
from worker.main import push_action_hash, push_action_summary
from worker.models import ClaimedTask, ResultStatus

CAPS = ["read_repo", "edit_branch", "run_tests", "git_commit", "git_push"]


def _executor(repo: RepoInfo, backend: FakeBackend):
    executor = build_executor(repo, backend, commands={"unit-tests": SUCCESS_CMD})
    executor.approval_poll_seconds = 0.1
    executor.approval_expiry_grace_seconds = 0.2
    return executor


async def _wait_for_approval(backend: FakeBackend, task_id: str, timeout: float = 10.0) -> dict:
    for _ in range(int(timeout / 0.02)):
        approval = backend.last_approval(task_id)
        if approval is not None:
            return approval
        await asyncio.sleep(0.02)
    raise AssertionError("the worker never asked for approval")


def _local_branch_sha(repo: RepoInfo, branch: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo.repo_path), "rev-parse", branch],
        check=True, capture_output=True, text=True,
    ).stdout.strip()


def test_action_hash_formula_matches_the_backend() -> None:
    """sha256 hex of "<task_id>|<action_summary>" — the contract's Approval.action_hash."""
    summary = push_action_summary("ai/task-abc-a1")
    assert summary == "git push origin ai/task-abc-a1"
    assert push_action_hash("t-1", summary) == hashlib.sha256(b"t-1|git push origin ai/task-abc-a1").hexdigest()


@pytest.mark.asyncio
async def test_approved_push_lands_in_origin_with_evidence(git_repo_with_origin: RepoInfo) -> None:
    repo = git_repo_with_origin
    backend = FakeBackend()
    task_id = backend.add_task(instruction="add a note", granted_capabilities=CAPS)
    executor = _executor(repo, backend)
    claimed = ClaimedTask.model_validate(backend._claimed(task_id))

    async def approve_when_asked() -> None:
        approval = await _wait_for_approval(backend, task_id)
        assert backend.tasks[task_id]["state"] == "awaiting_approval"
        backend.decide(task_id, "approved")
        return approval

    approval, result = await asyncio.wait_for(
        asyncio.gather(approve_when_asked(), executor.execute(claimed)), timeout=30
    )

    branch = f"ai/task-{task_id[2:]}-a1"
    assert result is not None and result.status is ResultStatus.COMPLETED
    assert result.commit_created is True and result.pushed is True
    assert result.error is None
    # The §13 event payload, verbatim.
    [event] = backend.events_of(task_id, "task.awaiting_approval")
    assert event["payload"] == {
        "capability": "git_push",
        "action_summary": f"git push origin {branch}",
        "risk_level": "git_write",
        "branch": branch,
        "commit": _local_branch_sha(repo, branch),
    }
    assert approval["action_hash"] == push_action_hash(task_id, f"git push origin {branch}")
    # Evidence: the bare origin now holds the branch at the worker's commit...
    assert remote_branch_sha(repo.origin_path, branch) == _local_branch_sha(repo, branch)
    # ...and the submitted result says so (and only after the decision).
    submitted = next(iter(backend.results.values()))
    assert submitted["pushed"] is True and submitted["commit_created"] is True
    types = backend.event_types(task_id)
    assert types.index("task.awaiting_approval") < types.index("task.approval.decided")
    assert types.index("task.approval.decided") < types.index("task.completed")


@pytest.mark.asyncio
async def test_hash_mismatch_never_pushes(git_repo_with_origin: RepoInfo) -> None:
    repo = git_repo_with_origin
    backend = FakeBackend()
    task_id = backend.add_task(instruction="add a note", granted_capabilities=CAPS)
    executor = _executor(repo, backend)
    claimed = ClaimedTask.model_validate(backend._claimed(task_id))

    async def approve_another_action() -> None:
        await _wait_for_approval(backend, task_id)
        # An "approved" approval that binds to a different action (e.g. a stale UI).
        backend.tasks[task_id]["last_approval"]["action_hash"] = "0" * 64
        backend.decide(task_id, "approved")

    _, result = await asyncio.wait_for(
        asyncio.gather(approve_another_action(), executor.execute(claimed)), timeout=30
    )
    branch = f"ai/task-{task_id[2:]}-a1"
    assert result.status is ResultStatus.COMPLETED and result.pushed is False
    assert "action_hash does not match" in (result.error or "")
    assert remote_branch_sha(repo.origin_path, branch) is None
    assert next(iter(backend.results.values()))["pushed"] is False


@pytest.mark.asyncio
async def test_rejected_push_completes_without_pushing(git_repo_with_origin: RepoInfo) -> None:
    repo = git_repo_with_origin
    backend = FakeBackend()
    task_id = backend.add_task(instruction="add a note", granted_capabilities=CAPS)
    executor = _executor(repo, backend)
    claimed = ClaimedTask.model_validate(backend._claimed(task_id))

    async def reject_when_asked() -> None:
        await _wait_for_approval(backend, task_id)
        backend.decide(task_id, "rejected")

    _, result = await asyncio.wait_for(
        asyncio.gather(reject_when_asked(), executor.execute(claimed)), timeout=30
    )
    branch = f"ai/task-{task_id[2:]}-a1"
    assert result.status is ResultStatus.COMPLETED  # the commit is still valid work
    assert result.commit_created is True and result.pushed is False
    assert "push rejected by user" in (result.error or "")
    assert remote_branch_sha(repo.origin_path, branch) is None
    submitted = next(iter(backend.results.values()))
    assert submitted["status"] == "completed" and submitted["pushed"] is False
    assert "task.completed" in backend.event_types(task_id)


@pytest.mark.asyncio
async def test_expired_approval_completes_with_note(git_repo_with_origin: RepoInfo) -> None:
    repo = git_repo_with_origin
    backend = FakeBackend()
    backend.approval_ttl_seconds = 0.1  # nobody decides; expires_at + grace passes
    task_id = backend.add_task(instruction="add a note", granted_capabilities=CAPS)
    executor = _executor(repo, backend)
    claimed = ClaimedTask.model_validate(backend._claimed(task_id))

    result = await asyncio.wait_for(executor.execute(claimed), timeout=30)
    branch = f"ai/task-{task_id[2:]}-a1"
    assert result.status is ResultStatus.COMPLETED and result.pushed is False
    assert "push approval expired" in (result.error or "")
    assert remote_branch_sha(repo.origin_path, branch) is None
    assert backend.results, "the task was still finalized"


@pytest.mark.asyncio
async def test_task_failed_while_waiting_posts_no_result(git_repo_with_origin: RepoInfo) -> None:
    repo = git_repo_with_origin
    backend = FakeBackend()
    task_id = backend.add_task(instruction="add a note", granted_capabilities=CAPS)
    executor = _executor(repo, backend)
    claimed = ClaimedTask.model_validate(backend._claimed(task_id))

    async def fail_while_waiting() -> None:
        await _wait_for_approval(backend, task_id)
        backend.set_state(task_id, "failed")  # e.g. the scheduler/operator killed it

    _, result = await asyncio.wait_for(
        asyncio.gather(fail_while_waiting(), executor.execute(claimed)), timeout=30
    )
    branch = f"ai/task-{task_id[2:]}-a1"
    assert result is None  # dropped: the backend already finalized the task
    assert backend.results == {} and backend.result_submissions == []
    assert remote_branch_sha(repo.origin_path, branch) is None
    assert "task.completed" not in backend.event_types(task_id)


@pytest.mark.asyncio
async def test_no_origin_means_no_approval_requested(git_repo: RepoInfo) -> None:
    backend = FakeBackend()
    task_id = backend.add_task(instruction="add a note", granted_capabilities=CAPS)
    executor = _executor(git_repo, backend)
    claimed = ClaimedTask.model_validate(backend._claimed(task_id))

    result = await asyncio.wait_for(executor.execute(claimed), timeout=30)
    assert result.status is ResultStatus.COMPLETED
    assert result.commit_created is True and result.pushed is False
    assert "no 'origin' remote" in (result.error or "")
    assert "task.awaiting_approval" not in backend.event_types(task_id)
    assert backend.last_approval(task_id) is None


@pytest.mark.asyncio
async def test_git_push_without_commit_is_skipped_with_note(git_repo_with_origin: RepoInfo) -> None:
    """git_push granted but git_commit not: nothing to push, no approval requested."""
    backend = FakeBackend()
    task_id = backend.add_task(
        instruction="add a note",
        granted_capabilities=["read_repo", "edit_branch", "run_tests", "git_push"],
    )
    executor = _executor(git_repo_with_origin, backend)
    claimed = ClaimedTask.model_validate(backend._claimed(task_id))

    result = await asyncio.wait_for(executor.execute(claimed), timeout=30)
    assert result.status is ResultStatus.COMPLETED
    assert result.commit_created is False and result.pushed is False
    assert "push skipped: no commit to push" in (result.error or "")
    assert "task.awaiting_approval" not in backend.event_types(task_id)


@pytest.mark.asyncio
async def test_approval_wait_does_not_count_against_runtime_cap(
    git_repo_with_origin: RepoInfo,
) -> None:
    """A 2 s cap with a 3 s approval wait: the task still completes and pushes."""
    repo = git_repo_with_origin
    backend = FakeBackend()
    task_id = backend.add_task(
        instruction="add a note", granted_capabilities=CAPS, max_runtime_seconds=2
    )
    executor = _executor(repo, backend)
    claimed = ClaimedTask.model_validate(backend._claimed(task_id))

    async def approve_late() -> None:
        await _wait_for_approval(backend, task_id)
        await asyncio.sleep(3.0)
        backend.decide(task_id, "approved")

    _, result = await asyncio.wait_for(
        asyncio.gather(approve_late(), executor.execute(claimed)), timeout=40
    )
    assert result.status is ResultStatus.COMPLETED and result.pushed is True
