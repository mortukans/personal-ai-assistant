"""Secret / production-config exclusion.

Secrets and production configuration are excluded from model-readable context by
default (BUILD_SPEC §7, test CODE-02). The real adapter must route any file read
through :meth:`SecretsPolicy.read_for_model`, which denies excluded paths.
"""

from __future__ import annotations

import fnmatch
import os
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

DEFAULT_SECRET_GLOBS: tuple[str, ...] = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.pfx",
    "*.p12",
    "id_rsa*",
    "id_ed25519*",
    "*.secret",
    "*.secret.*",
    "secrets",
    "secrets/**",
    "**/secrets/**",
    ".ssh/**",
    "**/.ssh/**",
    "credentials",
    "credentials.*",
    "**/credentials/**",
    ".aws/**",
    "**/.aws/**",
    "*serviceaccount*.json",
    "config/production*",
    "config/prod*",
    "**/production.*",
    "**/prod.secrets.*",
)


class SecretAccessDenied(PermissionError):
    """Raised when a model-facing read targets an excluded (secret) path."""


@dataclass(slots=True)
class SecretsPolicy:
    root: str  # repo root; matching is done on the path relative to this
    globs: tuple[str, ...] = DEFAULT_SECRET_GLOBS

    def _rel_posix(self, path: str | os.PathLike[str]) -> str:
        abs_path = Path(os.path.realpath(os.fspath(path)))
        try:
            rel = abs_path.relative_to(Path(os.path.realpath(self.root)))
        except ValueError:
            # Outside the repo root entirely: treat as excluded (fail closed).
            return "__outside_root__"
        return PurePosixPath(*rel.parts).as_posix()

    def is_excluded(self, path: str | os.PathLike[str]) -> bool:
        rel = self._rel_posix(path)
        if rel == "__outside_root__":
            return True
        name = PurePosixPath(rel).name
        for pattern in self.globs:
            # Match against both the full relative path and the basename so that
            # bare patterns like ".env" catch nested occurrences too.
            if fnmatch.fnmatch(rel, pattern) or fnmatch.fnmatch(name, pattern):
                return True
            # ``secrets/**`` style: also treat a path *under* a matched dir as excluded.
            if pattern.endswith("/**") and (
                rel == pattern[:-3] or rel.startswith(pattern[:-3] + "/")
            ):
                return True
        return False

    def read_for_model(self, path: str | os.PathLike[str]) -> str:
        """Read a file's text for the model, denying excluded paths."""
        if self.is_excluded(path):
            raise SecretAccessDenied(
                f"read of {os.fspath(path)!r} denied: secret/production config is "
                "excluded from model-readable context"
            )
        return Path(path).read_text(encoding="utf-8")
