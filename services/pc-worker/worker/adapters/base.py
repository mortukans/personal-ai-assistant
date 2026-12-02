"""The ``CodingAgent`` adapter protocol (BUILD_SPEC §6).

An adapter turns a :class:`~worker.models.CodingJob` into file edits inside the
worktree and *requested* command runs. It returns a :class:`~worker.models.CodingResult`
as its proposal — but the worker re-derives the machine-verified fields (branch,
files_changed, test_results, pushed) from real git/test output before anything is
submitted. The model's self-report is never the result.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Protocol, runtime_checkable

from worker.models import CodingJob, CodingResult, ProjectPolicy, WorkerEvent

EmitFn = Callable[[WorkerEvent], Awaitable[None]]


@runtime_checkable
class CodingAgent(Protocol):
    async def run(
        self,
        job: CodingJob,
        policy: ProjectPolicy,
        emit: EmitFn,
    ) -> CodingResult: ...

    async def cancel(self) -> None: ...
