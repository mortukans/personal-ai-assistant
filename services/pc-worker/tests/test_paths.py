"""CODE-01: path traversal and symlink escape are rejected; in-root paths accepted."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from worker.security.paths import (
    PathPolicyError,
    resolve_within_roots,
    validate_within_roots,
)


def test_in_root_path_accepted(tmp_path: Path) -> None:
    root = tmp_path / "root"
    (root / "pkg").mkdir(parents=True)
    target = root / "pkg" / "file.py"
    target.write_text("x", encoding="utf-8")
    resolved = resolve_within_roots(target, [str(root)])
    assert resolved == Path(os.path.realpath(target))


def test_dotdot_traversal_rejected(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    outside = root / ".." / "escape.txt"
    assert not validate_within_roots(outside, [str(root)])
    with pytest.raises(PathPolicyError):
        resolve_within_roots(outside, [str(root)])


def test_absolute_path_outside_roots_rejected(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    other = tmp_path / "other" / "secret"
    other.parent.mkdir()
    other.write_text("x", encoding="utf-8")
    with pytest.raises(PathPolicyError):
        resolve_within_roots(other, [str(root)])


def test_empty_roots_fail_closed(tmp_path: Path) -> None:
    with pytest.raises(PathPolicyError):
        resolve_within_roots(tmp_path, [])


def test_symlink_escape_rejected(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    (outside_dir / "loot.txt").write_text("secret", encoding="utf-8")

    link = root / "link"
    try:
        os.symlink(outside_dir, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation not permitted on this platform/user")

    # A path that *looks* inside the root but resolves (via the symlink) outside it.
    escaped = link / "loot.txt"
    assert not validate_within_roots(escaped, [str(root)])
    with pytest.raises(PathPolicyError):
        resolve_within_roots(escaped, [str(root)])
