"""CODE-04: a non-zero test suite is reported truthfully as failed (no false success)."""

from __future__ import annotations

import pytest

from tests.conftest import FAIL_CMD, RepoInfo, build_executor
from tests.stub_backend import FakeBackend
from worker.models import ClaimedTask, ResultStatus


@pytest.mark.asyncio
async def test_failing_tests_reported_as_failed(git_repo: RepoInfo) -> None:
    backend = FakeBackend()
    task_id = backend.add_task(
        instruction="[mock:failure] please fail",  # the tag drives the mock into failure mode
        granted_capabilities=["read_repo", "edit_branch", "run_tests"],
    )
    executor = build_executor(git_repo, backend, commands={"unit-tests": FAIL_CMD})
    claimed = ClaimedTask.model_validate(backend._claimed(task_id))

    result = await executor.execute(claimed)

    assert result.status is ResultStatus.FAILED
    assert result.error, "failure must carry an error message"
    # The verified test_results reflect the real non-zero exit code.
    assert result.test_results, "test results were captured"
    assert any(tr.exit_code != 0 for tr in result.test_results)
    assert any(tr.failed >= 1 for tr in result.test_results)
    # A terminal failure event was emitted (exact enum string).
    assert "task.failed" in backend.event_types(task_id)
    assert "task.completed" not in backend.event_types(task_id)
