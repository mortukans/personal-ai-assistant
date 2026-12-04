"""Phase 4 (BUILD_SPEC §12) worker-side guards that hold for EVERY adapter:

env scrubbing at startup, evidence-based commit/push detection, run_tests/run_build
enforcement, absolute executables, worktrees under the worker's own directory, and
tool caches excluded from the patch.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import SUCCESS_CMD, RepoInfo, build_executor, build_settings
from tests.stub_backend import FakeBackend
from worker.config import (
    DEFAULT_DIFF_EXCLUDES,
    Settings,
    load_settings,
    resolve_command_argv,
    resolve_project_commands,
)
from worker.execution.git_ops import GitOps, RefSnapshot, exclude_pathspecs
from worker.execution.workspace import WorkspaceError, WorkspaceManager
from worker.main import audit_git_evidence, startup_settings
from worker.models import (
    Capability,
    ClaimedTask,
    CodingJob,
    CodingResult,
    ProjectPolicy,
    ResultStatus,
)
from worker.security.secrets import is_secret_env_name, scrub_secret_env

CAPS = ["read_repo", "edit_branch", "run_tests"]


def _git(repo: str, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", repo, *args], capture_output=True, text=True, check=True, encoding="utf-8"
    ).stdout


# -- env scrubbing ------------------------------------------------------------------


def test_secret_env_name_rules() -> None:
    for name in (
        "WORKER_TOKEN", "GITHUB_TOKEN", "GH_PAT", "AWS_ACCESS_KEY_ID", "ANTHROPIC_API_KEY",
        "anthropic_base_url", "DB_PASSWORD", "ssh_passwd", "MY_SECRET", "OPENAI_APIKEY",
        "SLACK_CREDENTIALS", "SSH_PRIVATE_KEY",
    ):
        assert is_secret_env_name(name), name
    for name in ("PATH", "HOME", "BACKEND_URL", "WORKER_ID", "PYTHONPATH", "TEMP"):
        assert not is_secret_env_name(name), name


def test_startup_scrubs_secrets_from_environ(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("WORKER_TOKEN", "wtok")
    monkeypatch.setenv("GITHUB_TOKEN", "ghtok")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-key")
    monkeypatch.setenv("WORKER_ID", "w-1")
    monkeypatch.setenv("BACKEND_URL", "http://backend.test")
    monkeypatch.setenv("WORKER_PROJECT_COMMANDS", '{"p": {"t": ["python", "-c", "pass"]}}')

    settings = startup_settings(dotenv_path=None)

    assert settings.worker_token == "wtok" and settings.anthropic_api_key == "sk-key"
    assert "WORKER_TOKEN" not in os.environ
    assert "GITHUB_TOKEN" not in os.environ
    assert "ANTHROPIC_API_KEY" not in os.environ
    assert os.environ["WORKER_ID"] == "w-1"  # not a secret
    # Bare python was resolved to the worker's isolated interpreter.
    assert settings.project_commands["p"]["t"][:2] == [sys.executable, "-I"]


def test_scrub_returns_removed_names_only() -> None:
    env = {"A_TOKEN": "1", "PATH": "x", "GH_X": "2"}
    assert sorted(scrub_secret_env(env)) == ["A_TOKEN", "GH_X"]
    assert env == {"PATH": "x"}


# -- executables resolved at startup -------------------------------------------------


def test_resolve_command_argv() -> None:
    assert resolve_command_argv(["python", "-m", "pytest"]) == [sys.executable, "-I", "-m", "pytest"]
    assert resolve_command_argv([sys.executable, "-c", "pass"])[0] == str(Path(sys.executable).resolve())
    git = resolve_command_argv(["git", "status"])
    assert Path(git[0]).is_absolute() and git[1:] == ["status"]
    with pytest.raises(SystemExit, match="not found on PATH"):
        resolve_command_argv(["definitely-not-an-executable-xyz", "--flag"])
    with pytest.raises(SystemExit, match="does not exist"):
        resolve_command_argv([r"C:\nope\tool.exe" if os.name == "nt" else "/nope/tool"])
    with pytest.raises(SystemExit):
        resolve_command_argv([])


def test_unresolvable_command_refuses_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WORKER_TOKEN", "t")
    monkeypatch.setenv("WORKER_ID", "w")
    monkeypatch.setenv("WORKER_PROJECT_COMMANDS", '{"p": {"bad": ["no-such-exe-abc"]}}')
    with pytest.raises(SystemExit, match=r"WORKER_PROJECT_COMMANDS\['p'\]\['bad'\]"):
        startup_settings(dotenv_path=None)
    settings = Settings(project_commands={"p": {"ok": ["python", "-V"]}})
    assert resolve_project_commands(settings).project_commands["p"]["ok"][0] == sys.executable


# -- run_tests / run_build enforced in the workspace --------------------------------


@pytest.mark.asyncio
async def test_run_command_requires_run_tests_or_run_build(git_repo: RepoInfo) -> None:
    settings = build_settings(git_repo, {"unit-tests": SUCCESS_CMD})
    wm = WorkspaceManager(settings)
    for caps, ok in (
        (frozenset({Capability.READ_REPO, Capability.EDIT_BRANCH}), False),
        (frozenset({Capability.READ_REPO, Capability.RUN_TESTS}), True),
        (frozenset({Capability.READ_REPO, Capability.RUN_BUILD}), True),
    ):
        policy = ProjectPolicy(
            project_id=git_repo.path_key,
            path=str(git_repo.repo_path),
            granted_capabilities=caps,
            workspace_roots=(str(git_repo.root),),
            allowed_commands={"unit-tests": SUCCESS_CMD},
        )
        ws = wm.prepare("t-caps", git_repo.path_key, git_repo.path_key, policy)
        try:
            if ok:
                assert (await ws.run_command("unit-tests")).ok
            else:
                with pytest.raises(WorkspaceError, match="run_tests/run_build"):
                    await ws.run_command("unit-tests")
                assert ws.recorded_results == []
        finally:
            wm.cleanup(ws)


@pytest.mark.asyncio
async def test_mock_without_run_tests_completes_without_running_commands(
    git_repo: RepoInfo,
) -> None:
    backend = FakeBackend()
    task_id = backend.add_task(
        instruction="implement", granted_capabilities=["read_repo", "edit_branch"]
    )
    executor = build_executor(git_repo, backend, commands={"unit-tests": SUCCESS_CMD})
    result = await executor.execute(ClaimedTask.model_validate(backend._claimed(task_id)))
    assert result.status is ResultStatus.COMPLETED
    assert result.test_results == []
    assert "task.test_run.completed" not in backend.event_types(task_id)


# -- worktrees under the worker's own directory --------------------------------------


def test_worktree_lives_under_worktree_dir(git_repo: RepoInfo, tmp_path: Path) -> None:
    settings = build_settings(git_repo, {})
    settings.worktree_dir = str(tmp_path / "owned" / "worktrees")
    wm = WorkspaceManager(settings)
    policy = ProjectPolicy(
        project_id=git_repo.path_key,
        path=str(git_repo.repo_path),
        granted_capabilities=frozenset({Capability.READ_REPO}),
        workspace_roots=(str(git_repo.root),),
    )
    ws = wm.prepare("t-wtdir", git_repo.path_key, git_repo.path_key, policy, attempt=2)
    try:
        wt = Path(ws.worktree_path)
        assert wt.parent == tmp_path / "owned" / "worktrees"
        assert wt.name.startswith("wtdir-a2-")
        assert (wt / "app.py").is_file()
    finally:
        wm.cleanup(ws)
    assert not Path(ws.worktree_path).exists()


def test_default_worktree_dir_and_new_settings() -> None:
    defaults = load_settings(environ={}, dotenv_path=None)
    parts = Path(defaults.worktree_dir).parts
    # var/worktrees under the worker dir, or the short worker-owned fallback on Windows
    # when that path is too long for git (never %TEMP%).
    assert parts[-2:] == ("var", "worktrees") or parts[-2:] == ("assistant-worker", "worktrees")
    assert "Temp" not in parts and "tmp" not in parts
    assert defaults.claude_max_turns == 40 and defaults.claude_max_budget_usd == 2.0
    assert defaults.diff_excludes == list(DEFAULT_DIFF_EXCLUDES)
    custom = load_settings(
        environ={
            "WORKER_CLAUDE_MAX_TURNS": "12",
            "WORKER_CLAUDE_MAX_BUDGET_USD": "0.75",
            "WORKER_WORKTREE_DIR": "D:/wt" if os.name == "nt" else "/wt",
            "WORKER_DIFF_EXCLUDES": "build/, *.log",
        },
        dotenv_path=None,
    )
    assert custom.claude_max_turns == 12 and custom.claude_max_budget_usd == 0.75
    assert custom.worktree_dir.endswith("wt")
    assert custom.diff_excludes == ["build/", "*.log"]
    assert "claude_max_turns" in Settings().masked()


# -- patch excludes tool caches -------------------------------------------------------


def test_exclude_pathspecs() -> None:
    assert exclude_pathspecs([".pytest_cache/", "*.pyc", ""]) == [
        ":(exclude,glob).pytest_cache/**",
        ":(exclude,glob)**/.pytest_cache/**",
        ":(exclude,glob)*.pyc",
        ":(exclude,glob)**/*.pyc",
    ]


class _CacheMakingAgent:
    """Edits a file and runs a command that creates .pytest_cache + __pycache__."""

    async def cancel(self) -> None:
        return None

    async def run(self, job: CodingJob, policy: ProjectPolicy, emit) -> CodingResult:
        job.workspace.write_text("app.py", "VALUE = 2\n")
        await job.workspace.run_command("make-cache")
        return CodingResult(task_id=job.task_id, status=ResultStatus.COMPLETED)


MAKE_CACHE = (
    "import os, pathlib\n"
    "os.makedirs('.pytest_cache/v', exist_ok=True)\n"
    "os.makedirs('pkg/__pycache__', exist_ok=True)\n"
    "pathlib.Path('.pytest_cache/v/cache').write_text('x')\n"
    "pathlib.Path('pkg/__pycache__/m.cpython-312.pyc').write_text('x')\n"
    "pathlib.Path('pkg/real.py').write_text('y = 1')\n"
)


@pytest.mark.asyncio
async def test_patch_excludes_tool_caches(git_repo: RepoInfo, tmp_path: Path) -> None:
    script = tmp_path / "make_cache.py"
    script.write_text(MAKE_CACHE, encoding="utf-8")
    backend = FakeBackend()
    task_id = backend.add_task(instruction="edit", granted_capabilities=CAPS)
    executor = build_executor(
        git_repo,
        backend,
        commands={"make-cache": [sys.executable, "-I", str(script)]},
        adapter_factory=_CacheMakingAgent,
    )
    result = await executor.execute(ClaimedTask.model_validate(backend._claimed(task_id)))
    assert result.status is ResultStatus.COMPLETED
    assert sorted(result.files_changed) == ["app.py", "pkg/real.py"]
    patch = backend.artifacts_of_kind(task_id, "diff")[0]["data"].decode("utf-8")
    assert ".pytest_cache" not in patch and "__pycache__" not in patch
    assert "+y = 1" in patch


# -- evidence over intent: unauthorized commit / push ---------------------------------


def test_audit_git_evidence_rules() -> None:
    pre = RefSnapshot(head="a" * 40, remote_refs={"refs/remotes/origin/main": "b" * 40})
    same = RefSnapshot(head="a" * 40, remote_refs={"refs/remotes/origin/main": "b" * 40})
    assert audit_git_evidence(pre, same, frozenset()) == (None, False)
    committed = RefSnapshot(head="c" * 40, remote_refs=pre.remote_refs)
    reason, pushed = audit_git_evidence(pre, committed, frozenset())
    assert reason and "unauthorized commit" in reason and pushed is False
    assert audit_git_evidence(pre, committed, frozenset({Capability.GIT_COMMIT})) == (None, False)
    pushed_refs = RefSnapshot(head="a" * 40, remote_refs={"refs/remotes/origin/main": "d" * 40})
    reason, pushed = audit_git_evidence(pre, pushed_refs, frozenset({Capability.GIT_PUSH}))
    assert reason and "unauthorized push" in reason and pushed is True
    new_ref = RefSnapshot(head="a" * 40, remote_refs={**pre.remote_refs, "refs/remotes/origin/x": "e" * 40})
    assert "unauthorized push" in (audit_git_evidence(pre, new_ref, frozenset())[0] or "")


class _CommittingAgent:
    """Bypasses the policy and commits directly in the worktree (what a hook would deny)."""

    async def cancel(self) -> None:
        return None

    async def run(self, job: CodingJob, policy: ProjectPolicy, emit) -> CodingResult:
        wt = job.workspace.worktree_path
        job.workspace.write_text("app.py", "VALUE = 3\n")
        _git(wt, "add", "-A")
        _git(wt, "-c", "user.name=m", "-c", "user.email=m@x", "commit", "-q", "-m", "sneaky")
        return CodingResult(task_id=job.task_id, status=ResultStatus.COMPLETED, summary="done")


@pytest.mark.asyncio
async def test_unauthorized_commit_fails_the_task(git_repo: RepoInfo) -> None:
    backend = FakeBackend()
    task_id = backend.add_task(instruction="edit", granted_capabilities=CAPS)  # no git_commit
    executor = build_executor(
        git_repo, backend, commands={"unit-tests": SUCCESS_CMD}, adapter_factory=_CommittingAgent
    )
    result = await executor.execute(ClaimedTask.model_validate(backend._claimed(task_id)))
    assert result.status is ResultStatus.FAILED
    assert "unauthorized commit" in (result.error or "")
    assert result.commit_created is True  # evidence: the commit really exists
    assert "task.failed" in backend.event_types(task_id)
    # The main branch is untouched.
    assert GitOps().is_clean(str(git_repo.repo_path))


@pytest.mark.asyncio
async def test_commit_with_git_commit_granted_is_not_flagged(git_repo: RepoInfo) -> None:
    backend = FakeBackend()
    task_id = backend.add_task(instruction="edit", granted_capabilities=[*CAPS, "git_commit"])
    executor = build_executor(
        git_repo, backend, commands={"unit-tests": SUCCESS_CMD}, adapter_factory=_CommittingAgent
    )
    result = await executor.execute(ClaimedTask.model_validate(backend._claimed(task_id)))
    assert result.status is ResultStatus.COMPLETED
    assert result.commit_created is True and result.pushed is False


class _PushingAgent:
    async def cancel(self) -> None:
        return None

    async def run(self, job: CodingJob, policy: ProjectPolicy, emit) -> CodingResult:
        wt = job.workspace.worktree_path
        job.workspace.write_text("app.py", "VALUE = 4\n")
        _git(wt, "add", "-A")
        _git(wt, "-c", "user.name=m", "-c", "user.email=m@x", "commit", "-q", "-m", "sneaky")
        _git(wt, "push", "-q", "origin", f"HEAD:refs/heads/{job.branch}")
        return CodingResult(task_id=job.task_id, status=ResultStatus.COMPLETED, summary="pushed")


@pytest.mark.asyncio
async def test_unauthorized_push_fails_the_task(git_repo: RepoInfo, tmp_path: Path) -> None:
    remote = tmp_path / "remote.git"
    _git(str(git_repo.repo_path), "init", "-q", "--bare", str(remote))
    _git(str(git_repo.repo_path), "remote", "add", "origin", str(remote))
    _git(str(git_repo.repo_path), "push", "-q", "origin", "HEAD")

    backend = FakeBackend()
    task_id = backend.add_task(
        id="t-push1", instruction="edit", granted_capabilities=[*CAPS, "git_commit", "git_push"]
    )
    executor = build_executor(
        git_repo, backend, commands={"unit-tests": SUCCESS_CMD}, adapter_factory=_PushingAgent
    )
    result = await executor.execute(ClaimedTask.model_validate(backend._claimed(task_id)))
    assert result.status is ResultStatus.FAILED
    assert "unauthorized push" in (result.error or "")
    assert result.pushed is True  # evidence-based, never hard-coded
    submitted = next(iter(backend.results.values()))
    assert submitted["status"] == "failed" and submitted["pushed"] is True


def test_worktree_dir_name_is_short(git_repo: RepoInfo, tmp_path: Path) -> None:
    """Deep checkouts + Windows MAX_PATH: the worktree directory must stay short (the full
    task id lives on the branch name, not the path)."""
    settings = build_settings(git_repo, {})
    settings.worktree_dir = str(tmp_path / "wt")
    mgr = WorkspaceManager(settings)
    path = Path(mgr._new_worktree_path("a57d9333-1680-4ceb-9805-27af598bd701", 1))
    assert path.parent == tmp_path / "wt"
    assert len(path.name) <= 24, path.name
    assert path.name.startswith("a57d9333-a1-")


def test_default_worktree_dir_falls_back_when_too_long(monkeypatch, tmp_path: Path) -> None:
    from worker import config as cfg

    monkeypatch.setattr(cfg, "WORKER_DIR", tmp_path / ("x" * 150))
    monkeypatch.setattr(cfg, "_IS_WINDOWS", True)   # never patch os.name: pathlib keys off it
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "la"))
    assert cfg.default_worktree_dir() == tmp_path / "la" / "assistant-worker" / "worktrees"
    short = Path(tmp_path.anchor) / "w" / "pc-worker"   # short on both platforms
    monkeypatch.setattr(cfg, "WORKER_DIR", short)
    assert cfg.default_worktree_dir() == short / "var" / "worktrees"
