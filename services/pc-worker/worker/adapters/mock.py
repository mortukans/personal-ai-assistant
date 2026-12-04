"""Deterministic mock adapter — the DEFAULT.

Provable offline with no credentials. Three modes, selected by a job field or an
instruction keyword:

* ``success``  — make a trivial edit on the worktree branch, emit analyzing/modifying/
  test_run.completed, return a ``completed`` result (worker captures the real diff and
  a passing test).
* ``failure``  — run a test command that exits non-zero; return ``failed`` truthfully.
* ``timeout``  — sleep past ``max_runtime`` so the orchestrator cancels it.

The mock only *requests* the worker-owned command run; it never fabricates evidence.
"""

from __future__ import annotations

import asyncio
import re

from worker.adapters.base import EmitFn
from worker.models import (
    Capability,
    CodingJob,
    CodingResult,
    EventType,
    ProjectPolicy,
    ResultStatus,
    WorkerEvent,
)

MOCK_TEST_COMMAND_ID = "unit-tests"
_MARKER_FILE = "AI_TASK_NOTES.md"


def detect_mode(instruction: str, explicit: str | None = None) -> str:
    """Pick success|failure|timeout from an explicit field or an instruction keyword.

    Keywords are matched as whole tokens, never substrings, so an ordinary word like
    "change" (which contains "hang") does not accidentally select timeout mode.
    """
    if explicit in {"success", "failure", "timeout"}:
        return explicit  # type: ignore[return-value]
    tokens = set(re.findall(r"[a-z0-9-]+", (instruction or "").lower()))
    if tokens & {"timeout", "hang", "hangs"}:
        return "timeout"
    if tokens & {"fail", "fails", "failing", "failure", "non-zero"}:
        return "failure"
    return "success"


class MockCodingAgent:
    """Implements the ``CodingAgent`` protocol deterministically."""

    def __init__(self) -> None:
        self._cancel = asyncio.Event()

    async def cancel(self) -> None:
        self._cancel.set()

    async def run(self, job: CodingJob, policy: ProjectPolicy, emit: EmitFn) -> CodingResult:
        if self._cancel.is_set():
            return self._canceled(job)
        if job.mode == "timeout":
            return await self._run_timeout(job, emit)
        return await self._run_edit(job, policy, emit, failing=job.mode == "failure")

    # -- modes ---------------------------------------------------------------

    async def _run_edit(
        self,
        job: CodingJob,
        policy: ProjectPolicy,
        emit: EmitFn,
        *,
        failing: bool,
    ) -> CodingResult:
        await emit(WorkerEvent(EventType.ANALYZING, {"note": "mock: reading repo"}))

        can_edit = policy.allows(Capability.EDIT_BRANCH) or policy.allows(Capability.FORMAT_CODE)
        if can_edit:
            # A trivial, deterministic edit on the isolated worktree branch.
            job.workspace.write_text(
                _MARKER_FILE,
                f"# AI task {job.task_id}\n\n{job.instruction.strip()}\n",
            )
            await emit(WorkerEvent(EventType.MODIFYING, {"files": [_MARKER_FILE]}))
        # else: read-only analysis — no modifications (CODE-05).

        if self._cancel.is_set():
            # Cancelled (runtime cap / backend cancel / kill switch): never start the
            # test command once we have been told to stop.
            return self._canceled(job)

        tests_ok = True
        if job.workspace.may_run_commands():
            result = await job.workspace.run_command(MOCK_TEST_COMMAND_ID)
            tests_ok = result.ok
            passed, failed = (1, 0) if result.ok else (0, 1)
            await emit(
                WorkerEvent(EventType.TEST_RUN_COMPLETED, {"passed": passed, "failed": failed})
            )
        # else: run_tests/run_build not granted — the workspace would refuse the run.

        status = ResultStatus.FAILED if failing or not tests_ok else ResultStatus.COMPLETED
        summary = (
            "mock: analyzed repo (read-only), tests run"
            if not can_edit
            else f"mock: wrote {_MARKER_FILE} and ran {MOCK_TEST_COMMAND_ID}"
        )
        # NB: the worker overrides files_changed/test_results from real evidence.
        return CodingResult(
            task_id=job.task_id,
            status=status,
            summary=summary,
            error=None if status is ResultStatus.COMPLETED else "mock: test suite failed",
        )

    async def _run_timeout(self, job: CodingJob, emit: EmitFn) -> CodingResult:
        await emit(WorkerEvent(EventType.ANALYZING, {"note": "mock: long-running"}))
        # Sleep well past max_runtime; the orchestrator's runtime cap cancels this.
        sleep_for = max(job.max_runtime_seconds, 1) + 30
        try:
            await asyncio.wait_for(self._cancel.wait(), timeout=sleep_for)
        except TimeoutError:
            pass
        # Reaching here means we were cancelled cooperatively.
        return self._canceled(job)

    @staticmethod
    def _canceled(job: CodingJob) -> CodingResult:
        return CodingResult(
            task_id=job.task_id,
            status=ResultStatus.CANCELED,
            summary="mock: canceled",
            error="canceled",
        )
