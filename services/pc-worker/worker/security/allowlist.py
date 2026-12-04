"""Executable + argument allowlists.

The worker never runs ``shell=True`` with raw model/user text. Every subprocess is
either (a) a named test/build command resolved from the per-project allowlist to a
fixed ``argv`` list, or (b) a git invocation whose subcommand is on the git allowlist.
``git push`` is NOT on the default git allowlist; it is reachable only through an
explicitly authorized path (BUILD_SPEC §7, test CODE-03), and even then only in
exactly one shape: ``git -C <worktree> push origin HEAD:refs/heads/<branch>``
(BUILD_SPEC §13). The model's own disallow list is unchanged: Claude never pushes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# Characters that must never appear in an allowlisted argument. Because we always
# invoke with a list argv and shell=False, these cannot cause shell injection, but
# we reject them as defense-in-depth against accidental shell-style arguments.
_FORBIDDEN_ARG_CHARS = set("&|;`$><\n\r")


class CommandNotAllowed(ValueError):
    """Raised when a command_id is not in the project allowlist or its argv is invalid."""


class GitCommandNotAllowed(ValueError):
    """Raised when a git subcommand is not permitted."""


def _validate_argv(argv: list[str]) -> list[str]:
    if not argv:
        raise CommandNotAllowed("empty argv")
    for arg in argv:
        if not isinstance(arg, str):
            raise CommandNotAllowed(f"non-string argument: {arg!r}")
        if any(ch in _FORBIDDEN_ARG_CHARS for ch in arg):
            raise CommandNotAllowed(f"argument contains a forbidden character: {arg!r}")
    return list(argv)


@dataclass(slots=True)
class CommandAllowlist:
    """Maps a ``command_id`` to a fixed argv. Nothing else is runnable."""

    commands: dict[str, list[str]] = field(default_factory=dict)

    def resolve(self, command_id: str) -> list[str]:
        if command_id not in self.commands:
            raise CommandNotAllowed(
                f"command_id {command_id!r} is not allowlisted for this project"
            )
        return _validate_argv(self.commands[command_id])

    def ids(self) -> list[str]:
        return list(self.commands)


# Read-only / safe-write git subcommands the worker uses. ``push`` is deliberately absent.
_DEFAULT_GIT_SUBCOMMANDS = frozenset(
    {
        "init",
        "config",
        "rev-parse",
        "status",
        "diff",
        "add",
        "branch",
        "checkout",
        "switch",
        "worktree",
        "log",
        "show",
        "ls-files",
        "symbolic-ref",
        "for-each-ref",  # remote-ref snapshots: push evidence (BUILD_SPEC §12)
        "commit",  # still gated by capability+approval at the orchestration layer
    }
)

# Subcommands that only run when a fresh approval is in hand.
_AUTHORIZED_GIT_SUBCOMMANDS = frozenset({"push"})

# The ONLY push the worker ever runs (BUILD_SPEC §13): the current worktree HEAD to
# the same-named branch on ``origin``. No force, no tags, no other remote/refspec.
PUSH_REMOTE = "origin"
_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")


def branch_name_ok(branch: str) -> bool:
    """A plain branch name: no leading dash/dot, no ``..``, no ``@{``, no trailing ``/``."""
    return bool(
        branch
        and _BRANCH_RE.match(branch)
        and ".." not in branch
        and "@{" not in branch
        and not branch.endswith("/")
        and not branch.endswith(".lock")
        and "//" not in branch
    )


def push_argv(worktree: str, branch: str) -> list[str]:
    """The allowlisted push argv tail: ``-C <worktree> push origin HEAD:refs/heads/<branch>``."""
    if not branch_name_ok(branch):
        raise GitCommandNotAllowed(f"refusing to push to branch name {branch!r}")
    return ["-C", worktree, "push", PUSH_REMOTE, f"HEAD:refs/heads/{branch}"]


def _push_shape_ok(args: list[str]) -> bool:
    try:
        idx = args.index("push")
    except ValueError:
        return False
    before, after = args[:idx], args[idx + 1:]
    # Only ``-C <worktree>`` may precede ``push`` (no ``-c`` overrides, no flags).
    if before and (len(before) != 2 or before[0] != "-C"):
        return False
    if len(after) != 2 or after[0] != PUSH_REMOTE:
        return False
    prefix = "HEAD:refs/heads/"
    return after[1].startswith(prefix) and branch_name_ok(after[1][len(prefix):])


@dataclass(slots=True)
class GitAllowlist:
    allowed: frozenset[str] = _DEFAULT_GIT_SUBCOMMANDS
    authorized: frozenset[str] = _AUTHORIZED_GIT_SUBCOMMANDS

    def validate(self, args: list[str], *, authorized: bool = False) -> list[str]:
        """Validate a git argv tail (everything after ``git``).

        ``authorized=True`` additionally permits the approval-gated subcommands
        (currently ``push``), and ``push`` is accepted only in its single allowed
        shape (``-C <worktree> push origin HEAD:refs/heads/<branch>``). Returns the
        validated args.
        """
        args = _validate_argv_git(args)
        sub = _first_subcommand(args)
        if sub in self.allowed:
            return args
        if sub in self.authorized:
            if not authorized:
                raise GitCommandNotAllowed(
                    f"git {sub!r} requires a fresh, granted approval and was not authorized"
                )
            if sub == "push" and not _push_shape_ok(args):
                raise GitCommandNotAllowed(
                    "git push is allowed only as "
                    f"'-C <worktree> push {PUSH_REMOTE} HEAD:refs/heads/<branch>'; got {args!r}"
                )
            return args
        raise GitCommandNotAllowed(f"git subcommand {sub!r} is not allowlisted")


def _validate_argv_git(args: list[str]) -> list[str]:
    for arg in args:
        if not isinstance(arg, str):
            raise GitCommandNotAllowed(f"non-string git argument: {arg!r}")
        if any(ch in _FORBIDDEN_ARG_CHARS for ch in arg):
            raise GitCommandNotAllowed(f"git argument contains a forbidden character: {arg!r}")
    return list(args)


def _first_subcommand(args: list[str]) -> str:
    # Skip leading ``-C <path>`` / ``-c key=value`` / global flags to find the subcommand.
    # ``-c`` is how the worker sets a per-command identity (user.name/user.email)
    # without ever touching global or repo config.
    i = 0
    while i < len(args):
        a = args[i]
        if a in {"-C", "-c"}:
            i += 2
            continue
        if a.startswith("-"):
            i += 1
            continue
        return a
    raise GitCommandNotAllowed("no git subcommand found")
