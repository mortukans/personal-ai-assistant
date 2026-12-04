"""Git operations via a subprocess allowlist.

Every git call goes through :class:`~worker.security.allowlist.GitAllowlist`; args are
a validated list and ``shell=True`` is never used. ``push`` is reachable only via
:meth:`GitOps.push`, which requires an explicit ``authorized=True`` that the
orchestrator sets only when a fresh approval was granted (BUILD_SPEC §7, CODE-03).
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass

from worker.security.allowlist import GitAllowlist


class GitError(RuntimeError):
    def __init__(self, args: list[str], returncode: int, output: str) -> None:
        super().__init__(f"git {' '.join(args)} failed ({returncode}): {output.strip()}")
        self.args_run = args
        self.returncode = returncode
        self.output = output


@dataclass(slots=True)
class DiffCapture:
    changed_files: list[str]
    diff_text: str


class GitOps:
    """Thin, allowlisted wrapper around the ``git`` CLI."""

    def __init__(self, allowlist: GitAllowlist | None = None, timeout: float = 120.0) -> None:
        self.allowlist = allowlist or GitAllowlist()
        self.timeout = timeout

    # -- low-level -----------------------------------------------------------

    def _run(self, args: list[str], *, authorized: bool = False) -> str:
        validated = self.allowlist.validate(args, authorized=authorized)
        proc = subprocess.run(
            ["git", *validated],
            capture_output=True,
            text=True,
            # Diffs are uploaded as bytes later; decode them as UTF-8 regardless of the
            # console code page (Windows defaults to cp1252 otherwise).
            encoding="utf-8",
            errors="replace",
            timeout=self.timeout,
            check=False,
        )
        if proc.returncode != 0:
            raise GitError(validated, proc.returncode, proc.stdout + proc.stderr)
        return proc.stdout

    # -- queries -------------------------------------------------------------

    def rev_parse_head(self, repo: str) -> str:
        return self._run(["-C", repo, "rev-parse", "HEAD"]).strip()

    def current_branch(self, repo: str) -> str:
        return self._run(["-C", repo, "rev-parse", "--abbrev-ref", "HEAD"]).strip()

    def status_porcelain(self, repo: str) -> str:
        return self._run(["-C", repo, "status", "--porcelain"])

    def is_clean(self, repo: str) -> bool:
        return self.status_porcelain(repo).strip() == ""

    # -- worktree lifecycle --------------------------------------------------

    def add_worktree(self, repo: str, worktree_path: str, branch: str, base: str = "HEAD") -> None:
        self._run(["-C", repo, "worktree", "add", "-b", branch, worktree_path, base])

    def remove_worktree(
        self, repo: str, worktree_path: str, *, delete_branch: str | None = None
    ) -> None:
        """Remove the worktree; optionally delete the branch that was created for it.

        ``--force`` discards the throwaway worktree; it never touches the main branch.
        ``delete_branch`` is the worker's own ``ai/task-…`` branch; deleting it is a
        local-only operation and is only requested for failed/canceled attempts.
        """
        try:
            self._run(["-C", repo, "worktree", "remove", "--force", worktree_path])
        except GitError:
            # Prune registration if the directory was already removed out from under us.
            self._run(["-C", repo, "worktree", "prune"])
        if delete_branch:
            self._run(["-C", repo, "branch", "-D", delete_branch])

    def branch_exists(self, repo: str, branch: str) -> bool:
        try:
            self._run(["-C", repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"])
        except GitError:
            return False
        return True

    # -- change capture (index only; NOT a commit) ---------------------------

    def stage_all(self, worktree: str) -> None:
        self._run(["-C", worktree, "add", "-A"])

    def capture_diff(self, worktree: str, base_head: str = "HEAD") -> DiffCapture:
        """Capture the real unified patch against ``base_head`` + the changed file list.

        Untracked files are registered as intent-to-add (``git add -A -N``) so they
        appear in the patch as ``new file`` hunks; the patch is therefore complete and
        re-applyable with ``git apply``. Intent-to-add only touches the worktree's
        index — it creates no commit, so no ``git_write`` effect occurs (BUILD_SPEC §7).
        """
        self._run(["-C", worktree, "add", "-A", "-N"])
        names = self._run(["-C", worktree, "diff", "--name-only", base_head, "--"])
        changed = [line.strip() for line in names.splitlines() if line.strip()]
        diff_text = self._run(["-C", worktree, "diff", "--no-color", base_head, "--"])
        return DiffCapture(changed_files=changed, diff_text=diff_text)

    # -- gated write operations ---------------------------------------------

    WORKER_IDENTITY_NAME = "Assistant Worker"
    WORKER_IDENTITY_EMAIL = "worker@local"

    def commit(self, worktree: str, message: str, *, authorized: bool) -> str:
        """Stage everything and commit as the worker identity (BUILD_SPEC §11).

        The identity is set per command with ``-c`` so neither global nor repo git
        config is ever modified. Hooks and signing are disabled for determinism. Only
        reachable when the orchestrator holds a granted ``git_commit`` capability.
        """
        if not authorized:
            raise GitError(["commit"], 1, "commit requires a granted git_commit capability")
        self.stage_all(worktree)
        self._run(
            [
                "-C",
                worktree,
                "-c",
                f"user.name={self.WORKER_IDENTITY_NAME}",
                "-c",
                f"user.email={self.WORKER_IDENTITY_EMAIL}",
                "-c",
                "commit.gpgsign=false",
                "commit",
                "--quiet",
                "--no-verify",
                "-m",
                message,
            ],
            authorized=True,
        )
        return self.rev_parse_head(worktree)

    def push(self, worktree: str, remote: str, branch: str, *, authorized: bool) -> None:
        """Push — ONLY when a fresh approval authorized it.

        Without ``authorized=True`` the git allowlist itself refuses ``push``.
        """
        self._run(["-C", worktree, "push", remote, branch], authorized=authorized)
