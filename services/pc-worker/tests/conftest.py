"""Shared test fixtures: a real on-disk git repo + a wired worker stack (offline)."""

from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.stub_backend import FakeBackend, make_client
from worker.client import BackendClient
from worker.config import Settings
from worker.execution.workspace import WorkspaceManager
from worker.main import JobExecutor

# Allowlisted test commands that avoid shell metacharacters (validated by the allowlist).
SUCCESS_CMD = [sys.executable, "-I", "-c", "raise SystemExit(0)"]
FAIL_CMD = [sys.executable, "-I", "-c", "raise SystemExit(1)"]

PATH_KEY = "p-test"
PROJECT_ID = "p-test"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )


@dataclass
class RepoInfo:
    root: Path
    repo_path: Path
    path_key: str = PATH_KEY
    origin_path: Path | None = None  # the bare ``origin`` (git_repo_with_origin)


@pytest.fixture
def git_repo(tmp_path: Path) -> RepoInfo:
    """A temp git repo (with an initial commit) inside an allowlisted root.

    Also seeds a secret file and a secrets/ directory for the secret-exclusion test.
    """
    root = tmp_path / "roots"
    repo = root / "demo-repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "Test Worker")
    _git(repo, "config", "commit.gpgsign", "false")

    (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / ".env").write_text("SECRET_TOKEN=do-not-read\n", encoding="utf-8")
    (repo / "secrets").mkdir()
    (repo / "secrets" / "prod.key").write_text("-----BEGIN KEY-----\n", encoding="utf-8")

    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "initial")
    return RepoInfo(root=root, repo_path=repo)


@pytest.fixture
def git_repo_with_origin(git_repo: RepoInfo, tmp_path: Path) -> RepoInfo:
    """The temp repo plus a bare ``origin`` remote (the only push target, BUILD_SPEC §13)."""
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True, capture_output=True)
    _git(git_repo.repo_path, "remote", "add", "origin", str(bare))
    git_repo.origin_path = bare
    return git_repo


def remote_branch_sha(bare: Path, branch: str) -> str | None:
    """``refs/heads/<branch>`` in the bare origin, or None when it does not exist."""
    proc = subprocess.run(
        ["git", "-C", str(bare), "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"],
        capture_output=True, text=True,
    )
    return proc.stdout.strip() or None if proc.returncode == 0 else None


def build_settings(repo: RepoInfo, commands: dict[str, list[str]] | None = None) -> Settings:
    return Settings(
        backend_url="http://backend.test",
        worker_token="worker-token",
        worker_id="w-test",
        claude_adapter="mock",
        workspace_roots=[str(repo.root)],
        projects={repo.path_key: str(repo.repo_path)},
        project_commands={repo.path_key: dict(commands or {})},
        poll_timeout_seconds=1,
        heartbeat_seconds=1,
        # Never spool into the real var/spool, nor build worktrees in var/worktrees, from tests.
        spool_dir=str(repo.root.parent / "spool"),
        worktree_dir=str(repo.root.parent / "worktrees"),
    )


def make_backend_client(backend: FakeBackend, *, max_retries: int = 4) -> BackendClient:
    return BackendClient(
        "http://backend.test",
        "worker-token",
        poll_timeout_seconds=1,
        max_retries=max_retries,
        client=make_client(backend),
    )


def build_executor(
    repo: RepoInfo,
    backend: FakeBackend,
    commands: dict[str, list[str]] | None = None,
    adapter_factory=None,
    *,
    max_retries: int = 4,
) -> JobExecutor:
    settings = build_settings(repo, commands)
    client = make_backend_client(backend, max_retries=max_retries)
    return JobExecutor(
        settings=settings,
        client=client,
        workspace_manager=WorkspaceManager(settings),
        adapter_factory=adapter_factory,
        cancel_poll_seconds=0.2,
    )
