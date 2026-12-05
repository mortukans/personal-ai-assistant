"""Worker run loop + job orchestrator.

Run loop: heartbeat (extends the lease while running) -> long-poll claim -> execute ->
submit. The orchestrator owns git/worktree/tests and builds the machine-verified
:class:`CodingResult`; the adapter's proposal is reconciled against real evidence.

Approval loop (BUILD_SPEC §13): with ``git_push`` granted, an ``origin`` remote and a
worker-identity commit on the attempt branch, the worker posts
``task.awaiting_approval`` and polls ``TaskDetail.last_approval`` until the human
decides. It pushes ONLY on an approval whose ``action_hash`` equals its own
sha256 of ``"<task_id>|git push origin <branch>"``; a rejection or expiry skips the
push and the task still completes (the commit is valid work). The wait never
counts against the runtime cap.

Server kill switch and revocation (BUILD_SPEC §14): the heartbeat response carries
``paused``; while paused the worker keeps heartbeating but never calls ``next-task``
(logged once per change). A 401 from heartbeat or next-task means the token was
revoked (or rotated past its grace): the running job is canceled through the
heartbeat-failure path and the run loop exits; it does not spin on a dead token.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from worker.adapters import build_adapter
from worker.adapters.base import CodingAgent
from worker.adapters.mock import detect_mode
from worker.client import BackendClient, BackendError
from worker.config import Settings, load_settings, resolve_project_commands
from worker.execution.git_ops import DiffCapture, GitError, RefSnapshot
from worker.execution.runner import RunResult
from worker.execution.workspace import Workspace, WorkspaceError, WorkspaceManager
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
from worker.security.allowlist import PUSH_REMOTE
from worker.security.keyring_store import KeyringUnavailable
from worker.security.killswitch import KillSwitch
from worker.security.secrets import scrub_secret_env
from worker.spool import ResultSpool, resubmit_spooled

log = logging.getLogger("pc_worker")

DIFF_ARTIFACT_NAME = "patch.diff"

# Task states that mean "stop running this job" (BUILD_SPEC §10): the backend has
# canceled it, expired it, or marked it failed (e.g. an approval was rejected).
_STOP_STATES = {"canceled", "expired", "failed"}

PAIR_HINT = "run `python -m worker.pair <challenge> --write-env .env` first"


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


def _idempotency_key(task_id: str, attempt: int) -> str:
    return f"result-{task_id}-{attempt}"


def push_action_summary(branch: str) -> str:
    """The exact command shown to the approver: ``git push origin <branch>``."""
    return f"git push {PUSH_REMOTE} {branch}"


def push_action_hash(task_id: str, action_summary: str) -> str:
    """sha256 hex of ``"<task_id>|<action_summary>"`` — the backend's ``Approval.action_hash``.

    Mirrors ``app.policy.canonical_action`` + ``app.ids.action_hash`` (and the contract's
    ``Approval.action_hash`` description), so the worker can verify independently that the
    approval it sees binds to the very push it is about to run.
    """
    return hashlib.sha256(f"{task_id}|{action_summary}".encode()).hexdigest()


# Outcomes of waiting for the approval decision (see JobExecutor._wait_for_push_decision).
PUSH_APPROVED = "approved"
PUSH_REJECTED = "rejected"
PUSH_EXPIRED = "expired"
PUSH_HASH_MISMATCH = "hash_mismatch"
PUSH_STOPPED = "stopped"  # the task hit a stop state (or a local stop) while waiting


def _join_notes(error: str | None, notes: list[str]) -> str | None:
    parts = [p for p in [error, *notes] if p]
    return "; ".join(parts) if parts else None


def audit_git_evidence(
    pre: RefSnapshot, post: RefSnapshot, granted: frozenset[Capability]
) -> tuple[str | None, bool]:
    """Compare the before/after ref snapshots (BUILD_SPEC §12, "evidence over intent").

    Returns ``(failure_reason, pushed)``. A commit on the attempt branch without
    ``git_commit`` granted is an "unauthorized commit"; any remote ref that moved,
    appeared or vanished is an "unauthorized push" (nothing in Phase 4 may push).
    ``pushed`` is true iff a remote ref changed — evidence, never the model's claim.
    """
    reasons: list[str] = []
    if post.head != pre.head and Capability.GIT_COMMIT not in granted:
        reasons.append(
            f"unauthorized commit: HEAD moved {pre.head[:12]} -> {post.head[:12]} "
            "without the git_commit capability"
        )
    moved = sorted(
        name
        for name in set(pre.remote_refs) | set(post.remote_refs)
        if pre.remote_refs.get(name) != post.remote_refs.get(name)
    )
    pushed = bool(moved)
    if moved:
        reasons.append(f"unauthorized push: remote ref(s) changed: {', '.join(moved)}")
    return ("; ".join(reasons) if reasons else None), pushed


def format_command_log(run: RunResult) -> bytes:
    """The log artifact for one allowlisted command: a short header + captured output."""
    flags = []
    if run.timed_out:
        flags.append("timed out")
    if run.canceled:
        flags.append("canceled")
    header = [
        f"$ {' '.join(run.argv)}",
        f"# command_id={run.command_id} exit_code={run.exit_code} "
        f"duration={run.duration_seconds:.1f}s" + (f" ({', '.join(flags)})" if flags else ""),
        "",
    ]
    return ("\n".join(header) + run.output).encode("utf-8", errors="replace")


@dataclass(slots=True)
class JobExecutor:
    """Runs a single claimed task to a verified result."""

    settings: Settings
    client: BackendClient
    workspace_manager: WorkspaceManager
    adapter_factory: Callable[[], CodingAgent] | None = None
    cancel_poll_seconds: float = 2.0
    killswitch: KillSwitch | None = None
    spool: ResultSpool | None = None
    # Approval loop (BUILD_SPEC §13): poll GET /v1/tasks/{id} every 2 s; give the
    # decision ``expires_at`` + 5 s of grace; never wait longer than the fallback.
    approval_poll_seconds: float = 2.0
    approval_expiry_grace_seconds: float = 5.0
    approval_fallback_wait_seconds: float = 900.0
    # Set by the run loop (e.g. heartbeat failures) to stop whatever job is running.
    _external_cancel_reason: str | None = None

    def __post_init__(self) -> None:
        if self.spool is None:
            self.spool = ResultSpool(self.settings.spool_dir)

    def request_cancel(self, reason: str) -> None:
        """Ask the currently running job (if any) to stop; picked up by the poller."""
        if self._external_cancel_reason is None:
            self._external_cancel_reason = reason

    def _make_adapter(self) -> CodingAgent:
        if self.adapter_factory is not None:
            return self.adapter_factory()
        return build_adapter(
            self.settings.claude_adapter,
            model=self.settings.claude_model,
            api_key=self.settings.anthropic_api_key,
            max_turns=self.settings.claude_max_turns,
            max_budget_usd=self.settings.claude_max_budget_usd,
        )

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
            requires_review=claimed.requires_review,
            max_runtime_seconds=claimed.max_runtime_seconds,
            push_authorized=push_authorized,
        )

    def _mock_mode(self, instruction: str) -> str:
        explicit = None if self.settings.mock_mode == "auto" else self.settings.mock_mode
        return detect_mode(instruction, explicit=explicit)

    async def execute(self, claimed: ClaimedTask) -> CodingResult | None:
        """Run one claimed task to a submitted, machine-verified result.

        Every failure path — including workspace/git preparation — ends in a
        ``POST …/result`` so the backend never waits on a job that died silently.
        The one exception: a task that reached a stop state (failed/canceled/
        expired) while waiting for a push approval is dropped without a result
        (the backend already finalized it) and ``None`` is returned.
        """
        self._external_cancel_reason = None
        idem = _idempotency_key(claimed.id, claimed.attempt)

        async def emit(event: WorkerEvent) -> None:
            with contextlib.suppress(BackendError):
                await self.client.post_event(claimed.id, event)

        granted = _capabilities(claimed.granted_capabilities)
        try:
            repo_path = self.workspace_manager.resolve_repo_path(
                claimed.path_key, claimed.project_id
            )
            push_ok = await self._push_authorized(claimed, granted)
            policy = self.build_policy(claimed, repo_path, granted, push_ok)
            workspace = self.workspace_manager.prepare(
                claimed.id,
                claimed.project_id or "",
                claimed.path_key,
                policy,
                attempt=claimed.attempt,
            )
        except Exception as exc:  # noqa: BLE001 - report prepare failure as a failed result
            log.exception("workspace preparation failed for task %s", claimed.id)
            failed = CodingResult(
                task_id=claimed.id,
                status=ResultStatus.FAILED,
                project_id=claimed.project_id,
                summary="workspace preparation failed",
                review_required=claimed.requires_review,
                error=f"workspace preparation failed: {exc}",
            )
            await emit(WorkerEvent(EventType.FAILED, {"error": failed.error}))
            await self.submit_or_spool(claimed, failed, idem)
            return failed

        adapter = self._make_adapter()
        adapter_error: str | None = None
        proposal: CodingResult | None = None
        result: CodingResult | None = None

        try:
            await emit(WorkerEvent(EventType.STARTED, {"attempt": claimed.attempt}))
            job = CodingJob(
                task_id=claimed.id,
                project_id=claimed.project_id or "",
                instruction=claimed.instruction,
                mode=self._mock_mode(claimed.instruction),
                branch=workspace.branch,
                max_runtime_seconds=claimed.max_runtime_seconds,
                workspace=workspace,
            )

            # Evidence over intent (BUILD_SPEC §12): HEAD + remote refs before the run.
            pre_refs = workspace.snapshot_refs()
            poller = asyncio.ensure_future(self._poll_for_cancel(claimed.id, workspace, adapter))
            try:
                proposal = await asyncio.wait_for(
                    adapter.run(job, policy, emit),
                    timeout=max(claimed.max_runtime_seconds, 1),
                )
            except TimeoutError:
                # Tell the adapter to stop BEFORE anything it relies on is torn down.
                # wait_for has already cancelled the adapter task, which killed any
                # child process tree it was awaiting (CommandRunner.run).
                await adapter.cancel()
                workspace.request_cancel("runtime cap exceeded; job canceled")
            except Exception as exc:  # noqa: BLE001 - surface adapter failure truthfully
                adapter_error = f"adapter error: {exc}"
                log.exception("adapter raised for task %s", claimed.id)
            finally:
                poller.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await poller

            # ...and after: an unauthorized commit or any moved remote ref fails the task.
            post_refs = workspace.snapshot_refs()
            audit_error, pushed = audit_git_evidence(pre_refs, post_refs, granted)
            if audit_error is not None:
                log.error("task %s: %s", claimed.id, audit_error)
                adapter_error = _join_notes(adapter_error, [audit_error])

            diff = workspace.capture_diff()
            result = self._verify(claimed, workspace, policy, proposal, adapter_error, diff)
            result.pushed = pushed
            # Edit retention (BUILD_SPEC §11): commit on the branch only with git_commit.
            notes = self._retain_edits(claimed, workspace, granted, result)
            # Evidence reaches the phone BEFORE the result that references it.
            diff_artifact_id, upload_notes = await self._upload_artifacts(
                claimed.id, workspace, diff, result
            )
            # git_push: ask the human, wait for the decision, push only on a match.
            push_notes = await self._approval_gated_push(claimed, workspace, granted, result)
            if push_notes is None:
                log.warning("task %s stopped while awaiting push approval; result dropped", claimed.id)
                return None
            result.error = _join_notes(result.error, [*notes, *upload_notes, *push_notes])
            await self._emit_terminal(emit, result, diff_artifact_id)
            await self.submit_or_spool(claimed, result, idem)
            return result
        finally:
            # The branch survives only when a worker-identity commit exists on it; the
            # edits of every other attempt live on as the uploaded patch artifact.
            keep = result is not None and result.commit_created
            self.workspace_manager.cleanup(workspace, keep_branch=keep)

    async def submit_or_spool(self, claimed: ClaimedTask, result: CodingResult, idem: str) -> None:
        """``POST …/result``; if it still fails after retries, spool it for re-delivery.

        A 404/409 means the task is gone or already finalized: nothing to spool.
        """
        try:
            await self.client.submit_result(claimed.id, result, idempotency_key=idem)
        except BackendError as exc:
            if exc.status in {404, 409}:
                log.warning("result for task %s not accepted (%s); dropping", claimed.id, exc)
                return
            assert self.spool is not None
            path = self.spool.write(claimed.id, claimed.attempt, result, idem)
            log.error("result for task %s undeliverable (%s); spooled to %s", claimed.id, exc, path)

    def _retain_edits(
        self,
        claimed: ClaimedTask,
        workspace: Workspace,
        granted: frozenset[Capability],
        result: CodingResult,
    ) -> list[str]:
        """Commit on the per-attempt branch iff ``git_commit`` was granted.

        ``commit_created`` is always taken from evidence (``HEAD != base_head``),
        never from intent. Returns notes for ``error`` (a failed commit attempt).
        ``pushed`` was already derived from the remote-ref snapshots; it is left alone.
        """
        notes: list[str] = []
        if (
            Capability.GIT_COMMIT in granted
            and result.files_changed
            and result.status is not ResultStatus.FAILED
        ):
            message = f"ai: task {claimed.id} attempt {claimed.attempt}"
            try:
                workspace.commit_as_worker(message)
            except (GitError, WorkspaceError) as exc:
                log.warning("commit on %s failed: %s", workspace.branch, exc)
                notes.append(f"git_commit granted but the commit failed: {exc}")
        try:
            result.commit_created = workspace.has_commit()
        except GitError as exc:
            log.warning("could not read HEAD of %s: %s", workspace.worktree_path, exc)
            result.commit_created = False
        return notes

    async def _approval_gated_push(
        self,
        claimed: ClaimedTask,
        workspace: Workspace,
        granted: frozenset[Capability],
        result: CodingResult,
    ) -> list[str] | None:
        """The git_push approval loop (BUILD_SPEC §13). Returns notes for ``error``.

        Preconditions for even asking: ``git_push`` granted, the task completed,
        a worker-identity commit on the attempt branch, and an ``origin`` remote.
        Then: POST ``task.awaiting_approval`` → poll ``last_approval`` → push only
        on ``approved`` with a matching ``action_hash`` and a ``decided_at``.
        ``result.pushed`` is set from remote-ref evidence alone. Returns ``None``
        when the task hit a stop state while waiting (caller drops the result).
        """
        if Capability.GIT_PUSH not in granted:
            return []
        if result.status is not ResultStatus.COMPLETED:
            return [f"push skipped: task {result.status.value}, nothing to push"]
        if not result.commit_created:
            return ["push skipped: no commit to push"]
        if not workspace.has_origin():
            return [f"push skipped: no {PUSH_REMOTE!r} remote in the repo"]

        branch = workspace.branch
        summary = push_action_summary(branch)
        expected_hash = push_action_hash(claimed.id, summary)
        try:
            commit = workspace.head()
        except GitError as exc:
            return [f"push skipped: could not read HEAD: {exc}"]
        try:
            await self.client.post_event(
                claimed.id,
                WorkerEvent(
                    EventType.AWAITING_APPROVAL,
                    {
                        "capability": Capability.GIT_PUSH.value,
                        "action_summary": summary,
                        "risk_level": "git_write",
                        "branch": branch,
                        "commit": commit,
                    },
                ),
            )
        except BackendError as exc:
            return [f"push skipped: approval could not be requested: {exc}"]

        outcome = await self._wait_for_push_decision(claimed.id, expected_hash)
        if outcome == PUSH_STOPPED:
            return None
        if outcome == PUSH_REJECTED:
            return ["push rejected by user"]
        if outcome == PUSH_EXPIRED:
            return ["push approval expired"]
        if outcome == PUSH_HASH_MISMATCH:
            return ["push skipped: approval action_hash does not match this push"]

        # Approved and bound to this exact push: run it, then look for evidence.
        before = workspace.remote_branch_tip()
        try:
            workspace.push_branch(authorized=True)
        except (GitError, WorkspaceError) as exc:
            log.warning("push of %s failed: %s", branch, exc)
            return [f"push approved but failed: {exc}"]
        after = workspace.remote_branch_tip()
        moved = after is not None and after != before
        result.pushed = moved
        if not moved:
            return [f"push ran but refs/remotes/{PUSH_REMOTE}/{branch} did not move; pushed=false"]
        if after != commit:
            return [f"pushed, but the remote tip {after[:12]} is not the approved commit {commit[:12]}"]
        return []

    def _local_stop_reason(self) -> str | None:
        if self.killswitch is not None and self.killswitch.engaged():
            return "local kill switch engaged"
        if self._external_cancel_reason is not None:
            return self._external_cancel_reason
        return None

    async def _wait_for_push_decision(self, task_id: str, expected_hash: str) -> str:
        """Poll ``GET /v1/tasks/{id}`` until the push decision is known.

        * ``approved`` + matching hash + ``decided_at`` → PUSH_APPROVED
        * ``approved`` with any other hash → PUSH_HASH_MISMATCH (never push)
        * ``rejected`` → PUSH_REJECTED
        * ``expires_at`` + grace passed (or the fallback wait) → PUSH_EXPIRED
        * task state failed/canceled/expired, or a local stop → PUSH_STOPPED
        This wait is outside the runtime cap by construction (it starts after the
        adapter run returned).
        """
        loop = asyncio.get_running_loop()
        fallback_deadline = loop.time() + max(self.approval_fallback_wait_seconds, 0.0)
        while True:
            await asyncio.sleep(self.approval_poll_seconds)
            stop = self._local_stop_reason()
            if stop is not None:
                log.warning("task %s: stop while awaiting approval: %s", task_id, stop)
                return PUSH_STOPPED
            try:
                detail = await self.client.get_task(task_id)
            except BackendError as exc:
                log.warning("task %s: approval poll failed: %s", task_id, exc)
                detail = None
            if detail is not None:
                if detail.state in _STOP_STATES:
                    return PUSH_STOPPED
                approval = detail.last_approval
                if approval is not None:
                    if approval.decision == "approved":
                        if approval.action_hash == expected_hash and approval.decided_at:
                            return PUSH_APPROVED
                        log.error(
                            "task %s: approval %s is for another action (hash mismatch)",
                            task_id, approval.id,
                        )
                        return PUSH_HASH_MISMATCH
                    if approval.decision == "rejected":
                        return PUSH_REJECTED
                    expires = _parse_iso(approval.expires_at)
                    if expires is not None:
                        grace = timedelta(seconds=self.approval_expiry_grace_seconds)
                        if _utcnow() >= expires + grace:
                            return PUSH_EXPIRED
            if loop.time() >= fallback_deadline:
                log.warning("task %s: no approval decision within the fallback wait", task_id)
                return PUSH_EXPIRED

    async def _upload_artifacts(
        self,
        task_id: str,
        workspace: Workspace,
        diff: DiffCapture,
        result: CodingResult,
    ) -> tuple[str | None, list[str]]:
        """Upload the patch (if anything changed) and one log per executed command.

        Fills ``result.artifacts`` with the ids the backend returned, diff first. An
        upload that fails after retries is simply omitted and noted — never a
        fabricated id. Returns ``(diff_artifact_id, notes)``.
        """
        ids: list[str] = []
        notes: list[str] = []
        diff_artifact_id: str | None = None

        async def upload(kind: str, name: str, data: bytes) -> str | None:
            try:
                meta = await self.client.upload_artifact(task_id, kind, name, data)
                artifact_id = str(meta["id"])
            except BackendError as exc:
                notes.append(f"{kind} artifact {name} not uploaded: {exc}")
                return None
            except (KeyError, TypeError, ValueError) as exc:
                notes.append(f"{kind} artifact {name} not uploaded: bad ArtifactMeta ({exc!r})")
                return None
            ids.append(artifact_id)
            return artifact_id

        if diff.changed_files:
            diff_artifact_id = await upload(
                "diff", DIFF_ARTIFACT_NAME, diff.diff_text.encode("utf-8", errors="replace")
            )
        seen: Counter[str] = Counter()
        for run in workspace.recorded_runs:
            seen[run.command_id] += 1
            n = seen[run.command_id]
            name = f"{run.command_id}.log" if n == 1 else f"{run.command_id}-{n}.log"
            await upload("log", name, format_command_log(run))

        result.artifacts = ids
        return diff_artifact_id, notes

    async def _poll_for_cancel(self, task_id: str, workspace, adapter: CodingAgent) -> None:
        """Stop the job when the backend, the kill switch, or the run loop says so."""
        while True:
            await asyncio.sleep(self.cancel_poll_seconds)
            reason: str | None = None
            if self.killswitch is not None and self.killswitch.engaged():
                reason = "canceled: local kill switch engaged"
            elif self._external_cancel_reason is not None:
                reason = f"canceled: {self._external_cancel_reason}"
            else:
                try:
                    detail = await self.client.get_task(task_id)
                except BackendError:
                    continue
                if detail.state in _STOP_STATES:
                    reason = f"canceled: backend task state is {detail.state!r}"
            if reason is not None:
                log.warning("stopping task %s: %s", task_id, reason)
                await adapter.cancel()
                workspace.request_cancel(reason)
                return

    def _verify(
        self,
        claimed: ClaimedTask,
        workspace,
        policy: ProjectPolicy,
        proposal: CodingResult | None,
        adapter_error: str | None,
        diff: DiffCapture,
    ) -> CodingResult:
        """Build the authoritative result from real git/test evidence.

        The adapter's proposal contributes only the human ``summary``. Every machine
        field is re-derived here (BUILD_SPEC §6). ``artifacts`` and ``commit_created``
        are filled in afterwards from the upload responses and git evidence.
        """
        test_results: list[TestResult] = workspace.recorded_results
        any_test_failed = any(tr.exit_code != 0 for tr in test_results)
        canceled = workspace.cancel_event.is_set()

        if canceled:
            status = ResultStatus.CANCELED
            adapter_error = adapter_error or workspace.cancel_reason or "canceled"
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
            artifacts=[],  # real ids only; set by _upload_artifacts
            commit_created=False,  # set from git evidence by _retain_edits
            pushed=False,  # set from the remote-ref snapshots by execute()
            error=error,
        )

    async def _emit_terminal(self, emit, result: CodingResult, diff_artifact_id: str | None) -> None:
        # task.diff.ready only when the diff really is fetchable (payload: artifact_id, files).
        if diff_artifact_id is not None:
            await emit(
                WorkerEvent(
                    EventType.DIFF_READY,
                    {"artifact_id": diff_artifact_id, "files": result.files_changed},
                )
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
        self.spool = ResultSpool(settings.spool_dir)
        self.executor = JobExecutor(
            settings,
            self.client,
            self.workspace_manager,
            killswitch=self.killswitch,
            spool=self.spool,
        )
        self._stop = asyncio.Event()
        # concurrency = 1 per workspace (repo path)
        self._repo_locks: dict[str, asyncio.Lock] = {}
        # After a 204 the server already held the long-poll open; this is only a
        # breather so a short/misconfigured server timeout can't become a hot loop.
        self.idle_pause_seconds = max(float(settings.idle_pause_seconds), 0.0)
        self.heartbeat_failures = 0
        # Server kill switch (BUILD_SPEC §14): set from the heartbeat response. While
        # True the loop never calls next-task; the heartbeat keeps running.
        self.paused = False
        # Set once the first heartbeat has been answered (ok or not) so the loop never
        # claims before it knows whether it is paused or revoked.
        self._first_heartbeat = asyncio.Event()
        # Why the loop stopped on its own (revocation); None for an operator stop.
        self.stop_reason: str | None = None

    def stop(self) -> None:
        self._stop.set()

    def _set_paused(self, paused: bool) -> None:
        if paused == self.paused:
            return
        self.paused = paused
        if paused:
            log.warning("worker paused by the backend: not claiming tasks until resumed")
        else:
            log.info("worker resumed by the backend: claiming tasks again")

    def _on_unauthorized(self, where: str, exc: BackendError) -> None:
        """The token is dead (revoked, or rotated past its grace): stop, don't spin."""
        if self.stop_reason is None:
            self.stop_reason = (
                f"worker token rejected by the backend on {where} (401): revoked or rotated; "
                "re-pair with `python -m worker.pair` or rotate with `python -m worker.rotate`"
            )
            log.error("%s; stopping", self.stop_reason)
        # Same path as a lost lease: whatever runs now must stop; the backend re-queues it.
        self.heartbeat_failures = max(
            self.heartbeat_failures, int(self.settings.heartbeat_failures_to_cancel)
        )
        self.executor.request_cancel("worker token revoked (401 on heartbeat); lease lost")
        self._stop.set()

    async def _heartbeat_loop(self) -> None:
        limit = max(int(self.settings.heartbeat_failures_to_cancel), 1)
        while not self._stop.is_set():
            try:
                status = await self.client.heartbeat(self.settings.worker_id)
                self.heartbeat_failures = 0
                self._set_paused(status.paused)
            except BackendError as exc:
                if exc.unauthorized:
                    self._on_unauthorized("heartbeat", exc)
                    self._first_heartbeat.set()
                    return
                self.heartbeat_failures += 1
                if self.heartbeat_failures <= limit:
                    log.warning("heartbeat failed (%d/%d): %s", self.heartbeat_failures, limit, exc)
                else:
                    log.warning(
                        "backend unreachable: %d consecutive heartbeat failures (%s)",
                        self.heartbeat_failures, exc,
                    )
                if self.heartbeat_failures == limit:
                    # The lease is as good as lost: the backend will recover and
                    # re-queue the task, so stop working on it to avoid a split brain.
                    self.executor.request_cancel(
                        f"{limit} consecutive heartbeat failures; lease presumed lost"
                    )
            finally:
                self._first_heartbeat.set()
            try:
                await asyncio.wait_for(
                    self._stop.wait(), timeout=self.settings.heartbeat_seconds
                )
            except TimeoutError:
                pass

    async def _pause(self, seconds: float) -> None:
        """Sleep, waking early on stop."""
        if seconds <= 0:
            await asyncio.sleep(0)
            return
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._stop.wait(), timeout=seconds)

    def _lock_for(self, repo_path: str) -> asyncio.Lock:
        lock = self._repo_locks.get(repo_path)
        if lock is None:
            lock = asyncio.Lock()
            self._repo_locks[repo_path] = lock
        return lock

    async def run(self) -> None:
        if not self.settings.worker_token or not self.settings.worker_id:
            raise RuntimeError(f"WORKER_TOKEN and WORKER_ID must be set: {PAIR_HINT}.")
        log.info("pc-worker starting: %s", self.settings.masked())
        heartbeat = asyncio.ensure_future(self._heartbeat_loop())
        try:
            await self.drain_spool()  # once at startup, then every iteration
            # Know whether we are paused/revoked before the first claim.
            await self._first_heartbeat.wait()
            while not self._stop.is_set():
                if self.killswitch.engaged():
                    log.warning(self.killswitch.reason())
                    await self._pause(5)
                    continue
                await self.drain_spool()
                if self.paused:
                    # Server kill switch: keep heartbeating (it clears the flag), never
                    # claim. Spooled results above still get delivered.
                    await self._pause(max(self.idle_pause_seconds, 0.5))
                    continue
                try:
                    claimed = await self.client.next_task(self.settings.worker_id)
                except BackendError as exc:
                    if exc.unauthorized:
                        self._on_unauthorized("next-task", exc)
                        break
                    log.warning("next-task failed: %s", exc)
                    await self._pause(2)
                    continue
                if claimed is None:
                    # 204 after the server-side long-poll (?wait=) expired.
                    await self._pause(self.idle_pause_seconds)
                    continue
                await self._dispatch(claimed)
        finally:
            heartbeat.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await heartbeat
            await self.client.aclose()
            if self.stop_reason is not None:
                log.error("pc-worker stopped: %s", self.stop_reason)

    async def drain_spool(self) -> int:
        """Re-submit results that could not be delivered earlier (same Idempotency-Key)."""
        try:
            return await resubmit_spooled(self.spool, self.client)
        except Exception:  # noqa: BLE001 - the spool must never take the loop down
            log.exception("spool drain failed")
            return 0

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
            await self.executor.submit_or_spool(
                claimed,
                CodingResult(
                    task_id=claimed.id,
                    status=ResultStatus.FAILED,
                    error=str(exc),
                    review_required=claimed.requires_review,
                ),
                _idempotency_key(claimed.id, claimed.attempt),
            )
            return
        async with self._lock_for(repo_path):
            try:
                await self.executor.execute(claimed)
            except Exception:  # noqa: BLE001 - never let one job kill the loop
                log.exception("job %s failed unexpectedly", claimed.id)


def startup_settings(
    environ: dict[str, str] | None = None,
    dotenv_path: str | os.PathLike[str] | None = ".env",
) -> Settings:
    """Load settings, then make the process safe to spawn children from (BUILD_SPEC §12).

    1. settings into memory (``.env`` + environment);
    2. every secret-hinted variable is removed from ``os.environ`` — tokens and keys
       live only in :class:`Settings` from here on, and the SDK gets the API key back
       through ``ClaudeAgentOptions(env=...)`` alone;
    3. every allowlisted executable is resolved to an absolute path, or the worker
       refuses to start (``SystemExit``).
    """
    try:
        settings = load_settings(environ=environ, dotenv_path=dotenv_path)
    except KeyringUnavailable as exc:
        raise SystemExit(f"WORKER_SECRETS_BACKEND=keyring: {exc}") from exc
    removed = scrub_secret_env(os.environ)
    if removed:
        log.info("scrubbed %d secret-hinted environment variable(s) from the process", len(removed))
    if not settings.worker_token or not settings.worker_id:
        raise SystemExit(f"WORKER_TOKEN and WORKER_ID are not set; {PAIR_HINT}.")
    resolve_project_commands(settings)  # raises SystemExit with a clear message
    return settings


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format='{"level":"%(levelname)s","logger":"%(name)s","msg":"%(message)s"}',
    )
    settings = startup_settings()
    worker = Worker(settings)
    try:
        asyncio.run(worker.run())
    except KeyboardInterrupt:
        return
    if worker.stop_reason is not None:
        # Revoked: exit non-zero so a supervisor (Scheduled Task) records a failure
        # instead of silently restarting a worker that can never authenticate again.
        raise SystemExit(3)


if __name__ == "__main__":
    main()
