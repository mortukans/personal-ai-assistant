"""Worker run loop + job orchestrator.

Run loop: heartbeat (extends the lease while running) -> long-poll claim -> execute ->
submit. The orchestrator owns git/worktree/tests and builds the machine-verified
:class:`CodingResult`; the adapter's proposal is reconciled against real evidence.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from worker.adapters import build_adapter
from worker.adapters.base import CodingAgent
from worker.adapters.mock import detect_mode
from worker.client import BackendClient, BackendError
from worker.config import Settings, load_settings
from worker.execution.workspace import WorkspaceManager
from worker.models import (
    Approval,
    Capability,
    ClaimedTask,
    CodingJob,
    CodingResult,
    EventType,
    ProjectPolicy,
    ResultStatus,
    TestResult,
    WorkerEvent,
)
from worker.security.killswitch import KillSwitch

log = logging.getLogger("pc_worker")

# Terminal task states that mean "stop running this job".
_CANCEL_STATES = {"canceled", "expired"}


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


def approval_is_fresh(approval: Approval | None, now: datetime | None = None) -> bool:
    """A fresh, approved, unexpired approval (safe default = deny on expiry)."""
    if approval is None or approval.decision != "approved":
        return False
    now = now or _utcnow()
    expires = _parse_iso(approval.expires_at)
    if expires is not None and now >= expires:
        return False
    return True


def _capabilities(names: list[str]) -> frozenset[Capability]:
    out: set[Capability] = set()
    for name in names:
        try:
            out.add(Capability(name))
        except ValueError:
            log.warning("ignoring unknown capability %r", name)
    return frozenset(out)


@dataclass(slots=True)
class JobExecutor:
    """Runs a single claimed task to a verified result."""

    settings: Settings
    client: BackendClient
    workspace_manager: WorkspaceManager
    adapter_factory: Callable[[], CodingAgent] | None = None
    cancel_poll_seconds: float = 2.0

    def _make_adapter(self) -> CodingAgent:
        if self.adapter_factory is not None:
            return self.adapter_factory()
        return build_adapter(self.settings.claude_adapter, model=self.settings.claude_model)

    def _resolve_commands(self, claimed: ClaimedTask) -> dict[str, list[str]]:
        key = claimed.path_key or claimed.project_id or ""
        cmds = self.settings.project_commands.get(key)
        if cmds is None and claimed.project_id:
            cmds = self.settings.project_commands.get(claimed.project_id)
        return dict(cmds or {})

    async def _push_authorized(self, claimed: ClaimedTask, granted: frozenset[Capability]) -> bool:
        """git_push requires the capability AND a fresh approval signalled by the backend."""
        if Capability.GIT_PUSH not in granted:
            return False
        try:
            detail = await self.client.get_task(claimed.id)
        except BackendError:
            return False
        return approval_is_fresh(detail.pending_approval)

    def build_policy(
        self,
        claimed: ClaimedTask,
        repo_path: str,
        granted: frozenset[Capability],
        push_authorized: bool,
    ) -> ProjectPolicy:
        return ProjectPolicy(
            project_id=claimed.project_id or "",
            path=repo_path,
            granted_capabilities=granted,
            workspace_roots=tuple(self.settings.workspace_roots),
            allowed_commands=self._resolve_commands(claimed),
            requires_review=True,
            max_runtime_seconds=claimed.max_runtime_seconds,
            push_authorized=push_authorized,
        )

    async def execute(self, claimed: ClaimedTask) -> CodingResult:
        granted = _capabilities(claimed.granted_capabilities)
        repo_path = self.workspace_manager.resolve_repo_path(
            claimed.path_key, claimed.project_id
        )
        push_ok = await self._push_authorized(claimed, granted)
        policy = self.build_policy(claimed, repo_path, granted, push_ok)
        workspace = self.workspace_manager.prepare(
            claimed.id, claimed.project_id or "", claimed.path_key, policy
        )

        async def emit(event: WorkerEvent) -> None:
            with contextlib.suppress(BackendError):
                await self.client.post_event(claimed.id, event)

        adapter = self._make_adapter()
        canceled = False
        adapter_error: str | None = None
        proposal: CodingResult | None = None

        try:
            await emit(WorkerEvent(EventType.STARTED, {"attempt": claimed.attempt}))
            job = CodingJob(
                task_id=claimed.id,
                project_id=claimed.project_id or "",
                instruction=claimed.instruction,
                mode=detect_mode(claimed.instruction),
                branch=workspace.branch,
                max_runtime_seconds=claimed.max_runtime_seconds,
                workspace=workspace,
            )

            poller = asyncio.ensure_future(self._poll_for_cancel(claimed.id, workspace, adapter))
            try:
                proposal = await asyncio.wait_for(
                    adapter.run(job, policy, emit),
                    timeout=max(claimed.max_runtime_seconds, 1),
                )
            except TimeoutError:
                canceled = True
                workspace.request_cancel()
                await adapter.cancel()
                adapter_error = "runtime cap exceeded; job canceled"
            except Exception as exc:  # noqa: BLE001 - surface adapter failure truthfully
                adapter_error = f"adapter error: {exc}"
                log.exception("adapter raised for task %s", claimed.id)
            finally:
                poller.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await poller

            if workspace.cancel_event.is_set():
                canceled = True

            result = self._verify(claimed, workspace, policy, proposal, canceled, adapter_error)
            await self._emit_terminal(emit, workspace, result)
            await self.client.submit_result(
                claimed.id, result, idempotency_key=f"result-{claimed.id}-{claimed.attempt}"
            )
            return result
        finally:
            self.workspace_manager.cleanup(workspace)

    async def _poll_for_cancel(self, task_id: str, workspace, adapter: CodingAgent) -> None:
        while True:
            await asyncio.sleep(self.cancel_poll_seconds)
            try:
                detail = await self.client.get_task(task_id)
            except BackendError:
                continue
            if detail.state in _CANCEL_STATES:
                workspace.request_cancel()
                await adapter.cancel()
                return

    def _verify(
        self,
        claimed: ClaimedTask,
        workspace,
        policy: ProjectPolicy,
        proposal: CodingResult | None,
        canceled: bool,
        adapter_error: str | None,
    ) -> CodingResult:
        """Build the authoritative result from real git/test evidence.

        The adapter's proposal contributes only the human ``summary``. Every machine
        field is re-derived here (BUILD_SPEC §6).
        """
        diff = workspace.capture_diff()
        test_results: list[TestResult] = workspace.recorded_results
        any_test_failed = any(tr.exit_code != 0 for tr in test_results)

        if canceled:
            status = ResultStatus.CANCELED
        elif adapter_error is not None or any_test_failed:
            status = ResultStatus.FAILED
        elif proposal is not None and proposal.status is ResultStatus.FAILED:
            status = ResultStatus.FAILED
        else:
            status = ResultStatus.COMPLETED

        error = adapter_error
        if error is None and status is ResultStatus.FAILED and any_test_failed:
            error = "one or more test commands exited non-zero"

        summary = (proposal.summary if proposal and proposal.summary else "") or (
            f"{status.value}: {len(diff.changed_files)} file(s) changed"
        )

        return CodingResult(
            task_id=claimed.id,
            status=status,
            project_id=claimed.project_id,
            branch=workspace.branch,
            summary=summary,
            files_changed=diff.changed_files,
            test_results=test_results,
            review_required=policy.requires_review,
            artifacts=([f"diff-ref:{uuid.uuid4().hex[:8]}"] if diff.changed_files else []),
            # Commit/push only ever happen behind a granted capability + fresh approval.
            # This worker never auto-commits or auto-pushes, so both are false here.
            commit_created=False,
            pushed=False,
            error=error,
        )

    async def _emit_terminal(self, emit, workspace, result: CodingResult) -> None:
        if result.files_changed:
            await emit(
                WorkerEvent(EventType.DIFF_READY, {"files": result.files_changed})
            )
        terminal = {
            ResultStatus.COMPLETED: EventType.COMPLETED,
            ResultStatus.FAILED: EventType.FAILED,
            ResultStatus.CANCELED: EventType.CANCELED,
        }[result.status]
        await emit(WorkerEvent(terminal, {"review_required": result.review_required}))


class Worker:
    """Top-level run loop."""

    def __init__(self, settings: Settings, client: BackendClient | None = None) -> None:
        self.settings = settings
        self.client = client or BackendClient(
            settings.backend_url,
            settings.worker_token,
            poll_timeout_seconds=settings.poll_timeout_seconds,
            max_retries=settings.http_retries,
        )
        self.workspace_manager = WorkspaceManager(settings)
        self.killswitch = KillSwitch(file_path=settings.killswitch_file)
        self.executor = JobExecutor(settings, self.client, self.workspace_manager)
        self._stop = asyncio.Event()
        # concurrency = 1 per workspace (repo path)
        self._repo_locks: dict[str, asyncio.Lock] = {}
        self.idle_pause_seconds = 0.1

    def stop(self) -> None:
        self._stop.set()

    async def _heartbeat_loop(self) -> None:
        while not self._stop.is_set():
            with contextlib.suppress(BackendError):
                await self.client.heartbeat(self.settings.worker_id)
            try:
                await asyncio.wait_for(
                    self._stop.wait(), timeout=self.settings.heartbeat_seconds
                )
            except TimeoutError:
                pass

    def _lock_for(self, repo_path: str) -> asyncio.Lock:
        lock = self._repo_locks.get(repo_path)
        if lock is None:
            lock = asyncio.Lock()
            self._repo_locks[repo_path] = lock
        return lock

    async def run(self) -> None:
        if not self.settings.worker_token or not self.settings.worker_id:
            raise RuntimeError(
                "WORKER_TOKEN and WORKER_ID must be set (run the pairing helper first)."
            )
        log.info("pc-worker starting: %s", self.settings.masked())
        heartbeat = asyncio.ensure_future(self._heartbeat_loop())
        try:
            while not self._stop.is_set():
                if self.killswitch.engaged():
                    log.warning(self.killswitch.reason())
                    await asyncio.sleep(5)
                    continue
                try:
                    claimed = await self.client.next_task(self.settings.worker_id)
                except BackendError as exc:
                    log.warning("next-task failed: %s", exc)
                    await asyncio.sleep(2)
                    continue
                if claimed is None:
                    # 204: the server already held the long-poll open. A short idle
                    # pause yields the loop and avoids a hot spin if the poll returns
                    # instantly (e.g. a misconfigured/short server timeout).
                    await asyncio.sleep(self.idle_pause_seconds)
                    continue
                await self._dispatch(claimed)
        finally:
            heartbeat.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await heartbeat
            await self.client.aclose()

    async def _dispatch(self, claimed: ClaimedTask) -> None:
        try:
            repo_path = self.workspace_manager.resolve_repo_path(
                claimed.path_key, claimed.project_id
            )
        except Exception as exc:  # noqa: BLE001 - reject unmapped/invalid path safely
            log.error("rejecting task %s: %s", claimed.id, exc)
            with contextlib.suppress(BackendError):
                await self.client.post_event(
                    claimed.id, WorkerEvent(EventType.FAILED, {"error": str(exc)})
                )
                await self.client.submit_result(
                    claimed.id,
                    CodingResult(
                        task_id=claimed.id,
                        status=ResultStatus.FAILED,
                        error=str(exc),
                        review_required=True,
                    ),
                    idempotency_key=f"result-{claimed.id}-reject",
                )
            return
        async with self._lock_for(repo_path):
            try:
                await self.executor.execute(claimed)
            except Exception:  # noqa: BLE001 - never let one job kill the loop
                log.exception("job %s failed unexpectedly", claimed.id)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format='{"level":"%(levelname)s","logger":"%(name)s","msg":"%(message)s"}',
    )
    settings = load_settings()
    worker = Worker(settings)
    try:
        asyncio.run(worker.run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
