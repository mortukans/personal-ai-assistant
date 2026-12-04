"""Git operations via a subprocess allowlist.

Every git call goes through :class:`~worker.security.allowlist.GitAllowlist`; args are
a validated list and ``shell=True`` is never used. ``push`` is reachable only via
:meth:`GitOps.push_branch`, which requires an explicit ``authorized=True`` that the
orchestrator sets only when a matching approval was decided (BUILD_SPEC §7/§13,
CODE-03), and which runs exactly ``git push origin HEAD:refs/heads/<branch>``.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass

from worker.security.allowlist import PUSH_REMOTE, GitAllowlist, push_argv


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


@dataclass(slots=True, frozen=True)
class RefSnapshot:
    """``HEAD`` of the worktree plus every ``refs/remotes/*`` tip of the repo.

    Taken before and after the adapter runs; the comparison is the only source of
    ``commit_created`` / ``pushed`` and of the "unauthorized commit/push" failures.
    """

    head: str
    remote_refs: dict[str, str]


def exclude_pathspecs(patterns: list[str] | tuple[str, ...]) -> list[str]:
    """Turn ``WORKER_DIFF_EXCLUDES`` patterns into git ``:(exclude,glob)`` pathspecs.

    A trailing ``/`` marks a directory (``name/**``). Every pattern is emitted both at
    the top level and at any depth (``**/pattern``) so nested caches are excluded too.
    """
    specs: list[str] = []
    for raw in patterns:
        pattern = raw.strip().replace("\\", "/").lstrip("/")
        if not pattern:
            continue
        if pattern.endswith("/"):
            pattern = pattern.rstrip("/") + "/**"
        specs.append(f":(exclude,glob){pattern}")
        if not pattern.startswith("**/"):
            specs.append(f":(exclude,glob)**/{pattern}")
    return specs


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

    def remote_refs(self, repo: str) -> dict[str, str]:
        """``refs/remotes/*`` -> object name. Empty when the repo has no remotes."""
        out = self._run(
            ["-C", repo, "for-each-ref", "--format=%(refname) %(objectname)", "refs/remotes"]
        )
        refs: dict[str, str] = {}
        for line in out.splitlines():
            name, _, sha = line.strip().partition(" ")
            if name and sha:
                refs[name] = sha
        return refs

    def snapshot_refs(self, worktree: str, repo: str) -> RefSnapshot:
        return RefSnapshot(head=self.rev_parse_head(worktree), remote_refs=self.remote_refs(repo))

    def remote_url(self, repo: str, remote: str = PUSH_REMOTE) -> str | None:
        """The configured URL of ``remote`` or None when the repo has no such remote."""
        try:
            out = self._run(["-C", repo, "config", "--get", f"remote.{remote}.url"])
        except GitError:
            return None
        return out.strip() or None

    def has_remote(self, repo: str, remote: str = PUSH_REMOTE) -> bool:
        return self.remote_url(repo, remote) is not None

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

    def capture_diff(
        self,
        worktree: str,
        base_head: str = "HEAD",
        excludes: list[str] | tuple[str, ...] = (),
    ) -> DiffCapture:
        """Capture the real unified patch against ``base_head`` + the changed file list.

        Untracked files are registered as intent-to-add (``git add -A -N``) so they
        appear in the patch as ``new file`` hunks; the patch is therefore complete and
        re-applyable with ``git apply``. Intent-to-add only touches the worktree's
        index — it creates no commit, so no ``git_write`` effect occurs (BUILD_SPEC §7).
        ``excludes`` (tool caches such as ``.pytest_cache/``) are applied as pathspec
        excludes to both the intent-to-add and the diff, so they never enter the patch.
        """
        pathspec = [".", *exclude_pathspecs(excludes)]
        self._run(["-C", worktree, "add", "-A", "-N", "--", *pathspec])
        names = self._run(["-C", worktree, "diff", "--name-only", base_head, "--", *pathspec])
        changed = [line.strip() for line in names.splitlines() if line.strip()]
        diff_text = self._run(["-C", worktree, "diff", "--no-color", base_head, "--", *pathspec])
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

    def push_branch(self, worktree: str, branch: str, *, authorized: bool) -> None:
        """``git push origin HEAD:refs/heads/<branch>`` from the worktree (BUILD_SPEC §13).

        ONLY when a matching approval authorized it: without ``authorized=True`` the
        git allowlist itself refuses ``push``, and with it only this exact shape is
        accepted. ``git push`` also updates ``refs/remotes/origin/<branch>``, which
        is the evidence the orchestrator requires before reporting ``pushed``.
        """
        self._run(push_argv(worktree, branch), authorized=authorized)
