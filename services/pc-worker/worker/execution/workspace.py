"""Isolated worktree lifecycle + worker-owned execution context.

A :class:`Workspace` is handed to the Tier-2 adapter as ``job.workspace``. The adapter
edits files under ``worktree_path`` and *requests* command runs via
:meth:`Workspace.run_command`; the worker owns the git diff capture and the recorded
test results. Nothing the adapter returns is trusted as evidence.
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from worker.config import Settings
from worker.execution.git_ops import DiffCapture, GitOps, RefSnapshot
from worker.execution.runner import CommandRunner, RunResult
from worker.models import Capability, ProjectPolicy, TestResult
from worker.security.allowlist import CommandAllowlist
from worker.security.paths import PathPolicyError, resolve_within_roots
from worker.security.secrets import SecretsPolicy, is_secret_env_name


class WorkspaceError(RuntimeError):
    pass


def _safe_child_env() -> dict[str, str]:
    """A process env for test/build children with worker secrets stripped out.

    ``worker.main`` already scrubs ``os.environ`` at startup (BUILD_SPEC §12); this is
    the same rule applied again, so a workspace built outside ``main()`` is safe too.
    """
    return {key: val for key, val in os.environ.items() if not is_secret_env_name(key)}


def _branch_suffix(task_id: str) -> str:
    suffix = re.sub(r"[^a-zA-Z0-9]+", "-", task_id).strip("-")
    if suffix.startswith("t-"):
        suffix = suffix[2:]
    return suffix or "job"


@dataclass(slots=True)
class Workspace:
    task_id: str
    project_id: str
    repo_path: str
    worktree_path: str
    branch: str
    base_head: str
    policy: ProjectPolicy
    _git: GitOps
    _runner: CommandRunner
    _commands: CommandAllowlist
    _secrets: SecretsPolicy
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    cancel_reason: str | None = None
    _recorded: list[TestResult] = field(default_factory=list)
    # Every allowlisted command run, with its captured output (uploaded as a log artifact).
    _runs: list[RunResult] = field(default_factory=list)
    diff_excludes: tuple[str, ...] = ()

    # -- adapter-facing surface ---------------------------------------------

    def resolve_in_worktree(self, rel_path: str) -> Path:
        """Resolve ``rel_path`` and refuse anything that escapes the worktree."""
        target = (Path(self.worktree_path) / rel_path).resolve()
        try:
            resolve_within_roots(target, (self.worktree_path,))
        except PathPolicyError as exc:
            raise WorkspaceError(str(exc)) from exc
        return target

    def read_for_model(self, rel_path: str) -> str:
        """Read a repo file for the model, denying secret/production paths."""
        target = self.resolve_in_worktree(rel_path)
        return self._secrets.read_for_model(target)

    def write_text(self, rel_path: str, content: str) -> None:
        """Write a file inside the worktree (edit capability required)."""
        if not self.policy.allows(Capability.EDIT_BRANCH) and not self.policy.allows(
            Capability.FORMAT_CODE
        ):
            raise WorkspaceError("edit_branch capability not granted; refusing to modify files")
        target = self.resolve_in_worktree(rel_path)
        if self._secrets.is_excluded(target):
            raise WorkspaceError(f"refusing to write secret/production path {rel_path!r}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    def may_run_commands(self) -> bool:
        """``run_tests`` or ``run_build`` granted: the only way a command may run."""
        return self.policy.allows(Capability.RUN_TESTS) or self.policy.allows(
            Capability.RUN_BUILD
        )

    async def run_command(self, command_id: str, timeout_seconds: float = 300.0) -> RunResult:
        """Run an allowlisted command in the worktree and record it as evidence.

        Requires a granted ``run_tests`` or ``run_build`` capability (BUILD_SPEC §12).
        """
        if not self.may_run_commands():
            raise WorkspaceError(
                "run_tests/run_build capability not granted; refusing to run "
                f"command {command_id!r}"
            )
        argv = self._commands.resolve(command_id)  # raises if not allowlisted
        result = await self._runner.run(
            command_id,
            argv,
            cwd=self.worktree_path,
            timeout_seconds=timeout_seconds,
            env=_safe_child_env(),
            cancel_event=self.cancel_event,
        )
        passed, failed = (1, 0) if result.ok else (0, 1)
        self._recorded.append(
            TestResult(
                command_id=command_id,
                passed=passed,
                failed=failed,
                exit_code=result.exit_code,
            )
        )
        self._runs.append(result)
        return result

    # -- worker-owned evidence ----------------------------------------------

    @property
    def recorded_results(self) -> list[TestResult]:
        return list(self._recorded)

    @property
    def recorded_runs(self) -> list[RunResult]:
        """The executed commands, in order, with their captured stdout+stderr."""
        return list(self._runs)

    def capture_diff(self) -> DiffCapture:
        """The real patch against ``base_head`` (untracked files included, caches excluded)."""
        return self._git.capture_diff(self.worktree_path, self.base_head, excludes=self.diff_excludes)

    def snapshot_refs(self) -> RefSnapshot:
        """``HEAD`` + remote-ref tips: the evidence for commit/push detection."""
        return self._git.snapshot_refs(self.worktree_path, self.repo_path)

    def secrets_policy(self) -> SecretsPolicy:
        """The secret-path policy rooted at the worktree (for the real adapter's hook)."""
        return self._secrets

    def commit_as_worker(self, message: str) -> bool:
        """Commit the worktree's changes on the per-attempt branch (git_commit required).

        Returns whether a commit now exists on the branch — taken from evidence
        (``HEAD != base_head``), never from intent.
        """
        if not self.policy.allows(Capability.GIT_COMMIT):
            raise WorkspaceError("git_commit capability not granted; refusing to commit")
        self._git.commit(self.worktree_path, message, authorized=True)
        return self.has_commit()

    def has_commit(self) -> bool:
        """Evidence that the branch moved past ``base_head``."""
        return self._git.rev_parse_head(self.worktree_path) != self.base_head

    def head(self) -> str:
        return self._git.rev_parse_head(self.worktree_path)

    def has_origin(self) -> bool:
        """Whether the repo has a remote named ``origin`` (the only push target)."""
        return self._git.has_remote(self.repo_path)

    def remote_branch_tip(self) -> str | None:
        """``refs/remotes/origin/<branch>`` of this attempt's branch, if the repo has it."""
        return self._git.remote_refs(self.repo_path).get(f"refs/remotes/origin/{self.branch}")

    def push_branch(self, *, authorized: bool) -> None:
        """Push this attempt's branch to ``origin`` — only after a matching approval."""
        if not self.policy.allows(Capability.GIT_PUSH):
            raise WorkspaceError("git_push capability not granted; refusing to push")
        self._git.push_branch(self.worktree_path, self.branch, authorized=authorized)

    def request_cancel(self, reason: str = "canceled") -> None:
        if self.cancel_reason is None:
            self.cancel_reason = reason
        self.cancel_event.set()


class WorkspaceManager:
    """Resolves projects to local paths and builds isolated worktrees."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.git = GitOps()

    def resolve_repo_path(self, path_key: str | None, project_id: str | None) -> str:
        """Map a path_key/project_id to an absolute repo path.

        The map lives only on the worker. A key that is not mapped, or a path that
        resolves outside the allowlisted roots, is rejected (BUILD_SPEC §7).
        """
        key = path_key or project_id
        if not key:
            raise WorkspaceError("no project path_key/project_id supplied")
        mapped = self.settings.projects.get(key)
        if mapped is None and project_id is not None:
            mapped = self.settings.projects.get(project_id)
        if mapped is None:
            raise WorkspaceError(f"path_key {key!r} is not in the worker project map")
        resolved = resolve_within_roots(mapped, self.settings.workspace_roots)
        if not resolved.is_dir():
            raise WorkspaceError(f"project path {resolved} does not exist")
        return str(resolved)

    def prepare(
        self,
        task_id: str,
        project_id: str,
        path_key: str | None,
        policy: ProjectPolicy,
        attempt: int = 1,
    ) -> Workspace:
        """Create an isolated worktree on a fresh ``ai/task-<id>-a<attempt>`` branch.

        The branch is per attempt so a retried task never collides with a branch a
        previous (completed) attempt left behind. Raises :class:`WorkspaceError` /
        :class:`GitError`; the executor reports those as a ``failed`` result.
        """
        repo_path = self.resolve_repo_path(path_key, project_id)
        base_head = self.git.rev_parse_head(repo_path)
        branch = f"ai/task-{_branch_suffix(task_id)}-a{max(int(attempt), 1)}"
        if self.git.branch_exists(repo_path, branch):
            raise WorkspaceError(
                f"branch {branch!r} already exists in {repo_path}; refusing to reuse it"
            )
        worktree_path = self._new_worktree_path(task_id, attempt)
        self.git.add_worktree(repo_path, worktree_path, branch, base=base_head)
        return Workspace(
            task_id=task_id,
            project_id=project_id,
            repo_path=repo_path,
            worktree_path=worktree_path,
            branch=branch,
            base_head=base_head,
            policy=policy,
            _git=self.git,
            _runner=CommandRunner(max_log_bytes=self.settings.max_log_bytes),
            _commands=CommandAllowlist(policy.allowed_commands),
            # Secret matching is done against the worktree (where the files actually
            # live); it mirrors the repo tree, so .env/secrets/** still match.
            _secrets=(
                SecretsPolicy(root=worktree_path, globs=policy.secret_globs)
                if policy.secret_globs
                else SecretsPolicy(root=worktree_path)
            ),
            diff_excludes=tuple(self.settings.diff_excludes),
        )

    def _new_worktree_path(self, task_id: str, attempt: int) -> str:
        """A fresh, non-existent directory under ``WORKER_WORKTREE_DIR`` (BUILD_SPEC §12).

        The worktree is the confinement root for everything the model may touch, so it
        lives under a directory the worker owns rather than ``%TEMP%``.
        """
        base = Path(self.settings.worktree_dir)
        base.mkdir(parents=True, exist_ok=True)
        # Keep the directory name short: the worktree path is a prefix of every path the
        # model and git touch, and Windows' 260-char limit bites on deep checkouts
        # ("could not create leading directories ... Filename too long"). The full task id
        # is on the branch name; the directory only needs to be unique.
        short = _branch_suffix(task_id)[:8]
        for _ in range(8):
            name = f"{short}-a{max(int(attempt), 1)}-{uuid.uuid4().hex[:6]}"
            candidate = base / name
            if not candidate.exists():
                # git worktree add refuses a pre-existing non-empty dir, so never create it.
                return str(candidate)
        raise WorkspaceError(f"could not allocate a worktree directory under {base}")

    def cleanup(self, workspace: Workspace, *, keep_branch: bool = False) -> None:
        """Tear down the worktree.

        ``keep_branch=True`` is used only when a worker-identity commit exists on the
        ``ai/task-…`` branch (``git_commit`` granted, BUILD_SPEC §11): the branch is
        the retained edit. Otherwise the branch is deleted on every terminal status —
        the edits are preserved as the uploaded ``patch.diff`` artifact instead, and a
        retry starts clean.
        """
        try:
            self.git.remove_worktree(
                workspace.repo_path,
                workspace.worktree_path,
                delete_branch=None if keep_branch else workspace.branch,
            )
        finally:
            shutil.rmtree(workspace.worktree_path, ignore_errors=True)
