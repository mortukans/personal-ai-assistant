"""Command + git allowlists: fixed argv only, no shell, push gated."""

from __future__ import annotations

import pytest

from worker.security.allowlist import (
    CommandAllowlist,
    CommandNotAllowed,
    GitAllowlist,
    GitCommandNotAllowed,
)


def test_command_allowlist_resolves_known_id() -> None:
    allow = CommandAllowlist({"unit-tests": ["python", "-m", "pytest", "-q"]})
    assert allow.resolve("unit-tests") == ["python", "-m", "pytest", "-q"]


def test_command_allowlist_rejects_unknown_id() -> None:
    allow = CommandAllowlist({"unit-tests": ["python"]})
    with pytest.raises(CommandNotAllowed):
        allow.resolve("rm-rf")


def test_command_allowlist_rejects_shell_metacharacters() -> None:
    allow = CommandAllowlist({"bad": ["python", "-c", "x; rm -rf /"]})
    with pytest.raises(CommandNotAllowed):
        allow.resolve("bad")


def test_git_allowlist_permits_read_ops() -> None:
    allow = GitAllowlist()
    assert allow.validate(["-C", "/repo", "status", "--porcelain"])
    assert allow.validate(["-C", "/repo", "diff", "--cached"])
    assert allow.validate(["-C", "/repo", "worktree", "add", "-b", "ai/task-x", "/wt", "HEAD"])


def test_git_allowlist_blocks_push_without_authorization() -> None:
    allow = GitAllowlist()
    shape = ["-C", "/repo", "push", "origin", "HEAD:refs/heads/ai/task-x-a1"]
    with pytest.raises(GitCommandNotAllowed):
        allow.validate(shape)
    assert allow.validate(shape, authorized=True) == shape
    # Authorization unlocks exactly that shape and nothing else (BUILD_SPEC §13).
    with pytest.raises(GitCommandNotAllowed):
        allow.validate(["-C", "/repo", "push", "origin", "main"], authorized=True)


def test_git_allowlist_blocks_unknown_subcommand() -> None:
    allow = GitAllowlist()
    with pytest.raises(GitCommandNotAllowed):
        allow.validate(["-C", "/repo", "gc", "--aggressive"])


def test_git_allowlist_rejects_forbidden_chars() -> None:
    allow = GitAllowlist()
    with pytest.raises(GitCommandNotAllowed):
        allow.validate(["-C", "/repo", "status", "&& rm -rf /"])
