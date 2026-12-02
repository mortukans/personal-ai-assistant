"""Path validation: reject traversal, symlink escape, and paths outside roots.

A candidate path is accepted only when its fully resolved (symlink-followed) real
location is inside one of the allowlisted roots. This covers both ``..`` traversal
and symlinks that point outside the allowed tree (BUILD_SPEC §7, test CODE-01).
"""

from __future__ import annotations

import os
from pathlib import Path


class PathPolicyError(ValueError):
    """Raised when a path violates the workspace root / traversal / symlink policy."""


def _real(path: str | os.PathLike[str]) -> Path:
    # os.path.realpath resolves symlinks and normalizes ``..`` without requiring
    # the final component to exist (important for not-yet-created worktrees).
    return Path(os.path.realpath(os.fspath(path)))


def _is_relative_to(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def resolve_within_roots(
    candidate: str | os.PathLike[str],
    roots: list[str] | tuple[str, ...],
) -> Path:
    """Return the resolved real path of ``candidate`` iff it is inside a root.

    Raises :class:`PathPolicyError` otherwise. Empty ``roots`` always rejects:
    fail closed rather than open.
    """
    if not roots:
        raise PathPolicyError("no workspace roots configured; refusing all paths")

    real_candidate = _real(candidate)
    for root in roots:
        real_root = _real(root)
        if real_candidate == real_root or _is_relative_to(real_candidate, real_root):
            return real_candidate

    raise PathPolicyError(
        f"path {os.fspath(candidate)!r} resolves to {real_candidate} which is outside "
        f"the allowlisted roots {tuple(str(_real(r)) for r in roots)}"
    )


def validate_within_roots(
    candidate: str | os.PathLike[str],
    roots: list[str] | tuple[str, ...],
) -> bool:
    """Boolean form of :func:`resolve_within_roots`."""
    try:
        resolve_within_roots(candidate, roots)
        return True
    except PathPolicyError:
        return False
