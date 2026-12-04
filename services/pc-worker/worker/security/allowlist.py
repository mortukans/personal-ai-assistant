"""Executable + argument allowlists.

The worker never runs ``shell=True`` with raw model/user text. Every subprocess is
either (a) a named test/build command resolved from the per-project allowlist to a
fixed ``argv`` list, or (b) a git invocation whose subcommand is on the git allowlist.
``git push`` is NOT on the default git allowlist; it is reachable only through an
explicitly authorized path (BUILD_SPEC §7, test CODE-03).
"""

from __future__ import annotations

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


@dataclass(slots=True)
class GitAllowlist:
    allowed: frozenset[str] = _DEFAULT_GIT_SUBCOMMANDS
    authorized: frozenset[str] = _AUTHORIZED_GIT_SUBCOMMANDS

    def validate(self, args: list[str], *, authorized: bool = False) -> list[str]:
        """Validate a git argv tail (everything after ``git``).

        ``authorized=True`` additionally permits the approval-gated subcommands
        (currently ``push``). Returns the validated args.
        """
        args = _validate_argv_git(args)
        sub = _first_subcommand(args)
        if sub in self.allowed:
            return args
        if sub in self.authorized:
            if authorized:
                return args
            raise GitCommandNotAllowed(
                f"git {sub!r} requires a fresh, granted approval and was not authorized"
            )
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
