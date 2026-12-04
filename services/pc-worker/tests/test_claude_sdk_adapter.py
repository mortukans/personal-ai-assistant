"""Phase 4 (BUILD_SPEC §12): the real adapter is confined, truthful and cancellable.

Runs against a fake ``claude_agent_sdk`` module (``tests/fake_claude_sdk.py``); nothing
here needs the package, an API key, or a network.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import pytest

from tests import fake_claude_sdk as fake
from tests.conftest import SUCCESS_CMD, RepoInfo, build_executor, build_settings
from tests.stub_backend import FakeBackend
from worker.adapters.claude_agent_sdk import (
    BASE_DISALLOWED_TOOLS,
    ClaudeAgentSDKAgent,
    ToolPolicy,
    decide_tool_use,
    scoped_bash_rule,
)
from worker.execution.workspace import WorkspaceManager
from worker.models import Capability, ClaimedTask, CodingJob, ProjectPolicy, ResultStatus
from worker.security.secrets import SecretsPolicy

PYTEST_CMD = [sys.executable, "-I", "-m", "pytest", "-q"]
CAPS_EDIT = frozenset({Capability.READ_REPO, Capability.EDIT_BRANCH, Capability.RUN_TESTS})


def _policy(repo: RepoInfo, caps: frozenset[Capability], commands=None) -> ProjectPolicy:
    return ProjectPolicy(
        project_id=repo.path_key,
        path=str(repo.repo_path),
        granted_capabilities=caps,
        workspace_roots=(str(repo.root),),
        allowed_commands=dict(commands if commands is not None else {"unit-tests": PYTEST_CMD}),
    )


class _Run:
    """A prepared worktree + job for driving the adapter directly."""

    def __init__(self, repo: RepoInfo, caps: frozenset[Capability], commands=None) -> None:
        self.settings = build_settings(repo, commands or {"unit-tests": PYTEST_CMD})
        self.wm = WorkspaceManager(self.settings)
        self.policy = _policy(repo, caps, commands)
        self.ws = self.wm.prepare("t-sdk", repo.path_key, repo.path_key, self.policy)
        self.job = CodingJob(
            task_id="t-sdk",
            project_id=repo.path_key,
            instruction="add a docstring to app.py",
            mode="real",
            branch=self.ws.branch,
            max_runtime_seconds=60,
            workspace=self.ws,
        )
        self.events: list = []

    async def emit(self, event) -> None:
        self.events.append(event)

    def close(self) -> None:
        self.wm.cleanup(self.ws)


# -- options ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_options_are_exactly_the_phase4_shape(
    git_repo: RepoInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = fake.install(monkeypatch)
    script.messages = [fake.ResultMessage(subtype="success", result="done")]
    run = _Run(git_repo, CAPS_EDIT)
    try:
        agent = ClaudeAgentSDKAgent(
            "claude-opus-5-5", api_key="sk-test-key", max_turns=7, max_budget_usd=0.5
        )
        result = await agent.run(run.job, run.policy, run.emit)
        opts = script.last_options
        assert opts is not None
        assert opts.cwd == run.ws.worktree_path
        assert opts.setting_sources == []
        assert opts.permission_mode == "default"
        assert opts.model == "claude-opus-5-5"
        assert opts.tools == [
            "Read", "Glob", "Grep", "Edit", "Write", "MultiEdit", "NotebookEdit", "Bash",
        ]
        assert opts.allowed_tools == ["Bash(python -m pytest -q *)"]
        assert opts.disallowed_tools == [*BASE_DISALLOWED_TOOLS, "WebFetch", "WebSearch"]
        assert opts.max_turns == 7 and opts.max_budget_usd == 0.5
        assert opts.env == {"ANTHROPIC_API_KEY": "sk-test-key"}
        assert opts.system_prompt["type"] == "preset"
        assert opts.system_prompt["preset"] == "claude_code"
        append = opts.system_prompt["append"]
        assert run.ws.branch in append and "unit-tests" in append and "add a docstring" in append
        assert "sk-test-key" not in append and str(git_repo.repo_path) not in append
        assert list(opts.hooks) == ["PreToolUse"]
        assert len(opts.hooks["PreToolUse"][0].hooks) == 1
        # The worker ran the allowlisted command itself after a successful result.
        assert result.status is ResultStatus.FAILED or result.status is ResultStatus.COMPLETED
        assert run.ws.recorded_results, "the worker ran the allowlisted test command"
    finally:
        run.close()


@pytest.mark.asyncio
async def test_tools_follow_capabilities(git_repo: RepoInfo, monkeypatch: pytest.MonkeyPatch) -> None:
    script = fake.install(monkeypatch)
    script.messages = [fake.ResultMessage(subtype="success")]

    # Read-only, no commands: Read/Glob/Grep only, no Bash rule, no key -> empty env.
    run = _Run(git_repo, frozenset({Capability.READ_REPO}), commands={})
    try:
        await ClaudeAgentSDKAgent().run(run.job, run.policy, run.emit)
        assert script.last_options.tools == ["Read", "Glob", "Grep"]
        assert script.last_options.allowed_tools == []
        assert script.last_options.env == {}
        assert run.ws.recorded_results == []  # run_tests not granted: nothing ran
    finally:
        run.close()

    # network_access: WebFetch/WebSearch appear in tools and leave disallowed_tools.
    run = _Run(git_repo, frozenset({Capability.READ_REPO, Capability.NETWORK_ACCESS}), commands={})
    try:
        await ClaudeAgentSDKAgent().run(run.job, run.policy, run.emit)
        assert script.last_options.tools == ["Read", "Glob", "Grep", "WebFetch", "WebSearch"]
        assert script.last_options.disallowed_tools == list(BASE_DISALLOWED_TOOLS)
    finally:
        run.close()

    # Commands allowlisted but run_tests/run_build not granted: no Bash at all.
    run = _Run(git_repo, frozenset({Capability.READ_REPO, Capability.EDIT_BRANCH}))
    try:
        await ClaudeAgentSDKAgent().run(run.job, run.policy, run.emit)
        assert "Bash" not in script.last_options.tools
        assert script.last_options.allowed_tools == []
    finally:
        run.close()


def test_scoped_bash_rule_uses_bare_interpreter_name() -> None:
    assert scoped_bash_rule(PYTEST_CMD) == "Bash(python -m pytest -q *)"
    assert scoped_bash_rule(["npm", "test"]) == "Bash(npm test *)"


# -- the hook: decision table -----------------------------------------------------


@pytest.fixture
def tool_policy(git_repo: RepoInfo) -> tuple[ToolPolicy, Path]:
    wt = git_repo.root / "wt"
    (wt / "src").mkdir(parents=True)
    (wt / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    (wt / ".env").write_text("SECRET=1\n", encoding="utf-8")
    outside = git_repo.root / "outside.txt"
    outside.write_text("nope\n", encoding="utf-8")
    policy = ToolPolicy.build(
        str(wt),
        ["Read", "Glob", "Grep", "Edit", "Write", "MultiEdit", "NotebookEdit", "Bash"],
        {"unit-tests": PYTEST_CMD, "lint": ["ruff", "check", "."]},
        secrets=SecretsPolicy(root=str(wt)),
    )
    return policy, wt


def test_hook_allows_allowlisted_command(tool_policy) -> None:
    policy, _ = tool_policy
    assert decide_tool_use("Bash", {"command": "python -m pytest -q"}, policy)[0]
    assert decide_tool_use("Bash", {"command": "python -m pytest -q tests/test_x.py"}, policy)[0]
    assert decide_tool_use("Bash", {"command": "ruff check ."}, policy)[0]
    # The worker's own -I and the absolute interpreter path are accepted too.
    assert decide_tool_use("Bash", {"command": f'"{sys.executable}" -I -m pytest -q'}, policy)[0]


def test_hook_denies_git_push_and_unlisted_bash(tool_policy) -> None:
    policy, _ = tool_policy
    for cmd in (
        "git push origin main",
        "git commit -m x",
        "curl https://example.invalid",
        "python -m pip install x",
        "python -m pytest -q && git push",
        "python -m pytest -q; curl x",
        "ruff check . | tee out",
        "python",
        "",
    ):
        allow, reason = decide_tool_use("Bash", {"command": cmd}, policy)
        assert not allow, cmd
        assert "denied" in reason


def test_hook_denies_paths_outside_worktree_and_secrets(tool_policy) -> None:
    policy, wt = tool_policy
    assert decide_tool_use("Read", {"file_path": "src/app.py"}, policy)[0]
    assert decide_tool_use("Edit", {"file_path": str(wt / "src" / "app.py")}, policy)[0]
    assert decide_tool_use("Glob", {"pattern": "**/*.py"}, policy)[0]  # cwd-rooted
    assert decide_tool_use("Grep", {"pattern": "x", "path": "src"}, policy)[0]

    denied = [
        ("Read", {"file_path": "..\\..\\.env"}),
        ("Read", {"file_path": "../outside.txt"}),
        ("Read", {"file_path": str(wt.parent / "outside.txt")}),  # absolute, outside
        ("Read", {"file_path": ".env"}),  # secret glob
        ("Write", {"file_path": str(wt / ".env")}),
        ("Edit", {"file_path": "secrets/prod.key"}),
        ("NotebookEdit", {"notebook_path": "../nb.ipynb"}),
        ("Glob", {"pattern": "*", "path": str(wt.parent)}),
        ("Grep", {"pattern": "x", "path": "../"}),
        ("Read", {}),
    ]
    for tool, tool_input in denied:
        allow, reason = decide_tool_use(tool, tool_input, policy)
        assert not allow, (tool, tool_input)
        assert "denied" in reason


@pytest.mark.skipif(os.name == "nt" and not hasattr(os, "symlink"), reason="no symlinks")
def test_hook_denies_symlink_escape(tool_policy) -> None:
    policy, wt = tool_policy
    link = wt / "escape"
    try:
        os.symlink(wt.parent / "outside.txt", link)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation not permitted on this host")
    allow, reason = decide_tool_use("Read", {"file_path": "escape"}, policy)
    assert not allow and "outside the worktree" in reason


def test_hook_denies_tools_outside_explicit_list(tool_policy) -> None:
    policy, _ = tool_policy
    allow, reason = decide_tool_use("WebFetch", {"url": "https://example.invalid"}, policy)
    assert not allow and "network_access" in reason
    allow, reason = decide_tool_use("Agent", {"prompt": "x"}, policy)
    assert not allow and "not enabled" in reason
    # A read-only policy denies edits even inside the worktree.
    ro = ToolPolicy.build(policy.worktree, ["Read", "Glob", "Grep"], {}, secrets=policy.secrets)
    assert not decide_tool_use("Edit", {"file_path": "src/app.py"}, ro)[0]
    assert not decide_tool_use("Bash", {"command": "python -m pytest -q"}, ro)[0]


# -- truthful results -------------------------------------------------------------


@pytest.mark.asyncio
async def test_error_result_is_failed_and_runs_no_tests(
    git_repo: RepoInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = fake.install(monkeypatch)
    script.messages = [fake.ResultMessage(subtype="error_max_turns", is_error=True)]
    run = _Run(git_repo, CAPS_EDIT)
    try:
        result = await ClaudeAgentSDKAgent().run(run.job, run.policy, run.emit)
        assert result.status is ResultStatus.FAILED
        assert result.error == "error_max_turns"
        assert run.ws.recorded_results == []
    finally:
        run.close()


@pytest.mark.asyncio
async def test_missing_result_message_is_failed(
    git_repo: RepoInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = fake.install(monkeypatch)
    script.messages = [fake.AssistantMessage(content=[fake.TextBlock("hi")])]
    run = _Run(git_repo, CAPS_EDIT)
    try:
        result = await ClaudeAgentSDKAgent().run(run.job, run.policy, run.emit)
        assert result.status is ResultStatus.FAILED and result.error == "no_result_message"
        assert run.ws.recorded_results == []
    finally:
        run.close()


@pytest.mark.asyncio
async def test_hooks_run_through_fake_client_and_progress_events_emitted(
    git_repo: RepoInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = fake.install(monkeypatch)
    script.messages = [
        fake.AssistantMessage(
            content=[
                fake.ToolUseBlock("1", "Read", {"file_path": "app.py"}),
                fake.ToolUseBlock("2", "Read", {"file_path": ".env"}),
                fake.ToolUseBlock("3", "Bash", {"command": "git push origin main"}),
                fake.ToolUseBlock("4", "Edit", {"file_path": "app.py", "old_string": "1", "new_string": "2"}),
            ]
        ),
        fake.ResultMessage(subtype="success", result="edited app.py"),
    ]
    run = _Run(git_repo, CAPS_EDIT, commands={"unit-tests": SUCCESS_CMD})
    try:
        agent = ClaudeAgentSDKAgent(progress_interval=0.0)
        result = await agent.run(run.job, run.policy, run.emit)
        assert [(t, d) for t, d, _ in script.hook_decisions] == [
            ("Read", "allow"), ("Read", "deny"), ("Bash", "deny"), ("Edit", "allow"),
        ]
        progress = [e.payload for e in run.events if e.type == "task.progress"]
        assert progress[0] == {"tool": "Read", "path": "app.py"}
        assert progress[1] == {
            "tool": "Read", "path": ".env", "denied": True, "reason": "Read denied: secret/production path",
        }
        assert progress[2]["tool"] == "Bash" and progress[2]["denied"] is True
        assert "path" not in progress[2] and "command" not in progress[2]
        assert progress[3] == {"tool": "Edit", "path": "app.py"}
        assert any(e.type == "task.modifying" and e.payload == {"files": ["app.py"]} for e in run.events)
        assert result.status is ResultStatus.COMPLETED
        assert result.summary == "edited app.py"
        assert len(run.ws.recorded_results) == 1
    finally:
        run.close()


@pytest.mark.asyncio
async def test_progress_events_are_throttled_but_denials_always_reported(
    git_repo: RepoInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = fake.install(monkeypatch)
    script.messages = [
        fake.AssistantMessage(
            content=[
                fake.ToolUseBlock("1", "Read", {"file_path": "app.py"}),
                fake.ToolUseBlock("2", "Read", {"file_path": "app.py"}),
                fake.ToolUseBlock("3", "Read", {"file_path": "../x"}),
                fake.ToolUseBlock("4", "Read", {"file_path": "app.py"}),
            ]
        ),
        fake.ResultMessage(subtype="success"),
    ]
    run = _Run(git_repo, CAPS_EDIT, commands={"unit-tests": SUCCESS_CMD})
    try:
        agent = ClaudeAgentSDKAgent(progress_interval=1000.0, clock=lambda: 1.0)
        await agent.run(run.job, run.policy, run.emit)
        progress = [e.payload for e in run.events if e.type == "task.progress"]
        assert progress == [
            {"tool": "Read", "path": "app.py"},
            {"tool": "Read", "path": "../x", "denied": True,
             "reason": "Read denied: path resolves outside the worktree"},
        ]
    finally:
        run.close()


# -- cancellation -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_worker_requested_interrupt_is_canceled_not_failed(
    git_repo: RepoInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = fake.install(monkeypatch)
    script.hang_until_interrupt = True
    run = _Run(git_repo, CAPS_EDIT)
    try:
        agent = ClaudeAgentSDKAgent()
        task = asyncio.ensure_future(agent.run(run.job, run.policy, run.emit))
        for _ in range(100):
            if "query" in script.calls:
                break
            await asyncio.sleep(0.01)
        await agent.cancel()
        result = await asyncio.wait_for(task, timeout=5)
        assert result.status is ResultStatus.CANCELED
        # interrupt() reached the live client before the teardown.
        assert script.calls == ["connect", "query", "interrupt", "disconnect"]
        assert run.ws.recorded_results == []
    finally:
        run.close()


@pytest.mark.asyncio
async def test_runtime_cap_interrupts_before_teardown(
    git_repo: RepoInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Through the executor: wait_for cancels run(); interrupt() still precedes disconnect()."""
    script = fake.install(monkeypatch)
    script.hang_until_interrupt = True
    script.messages = []
    killed: list[int | None] = []
    monkeypatch.setattr(ClaudeAgentSDKAgent, "_kill_cli_tree", staticmethod(killed.append))

    backend = FakeBackend()
    task_id = backend.add_task(
        instruction="x",
        granted_capabilities=["read_repo", "edit_branch", "run_tests"],
        max_runtime_seconds=1,
    )
    # The fake never ends the stream on its own, so the runtime cap must fire.
    original_wait = fake.ClaudeSDKClient.receive_response

    async def never_ending(self):
        async for m in original_wait(self):
            yield m
        await asyncio.sleep(30)

    monkeypatch.setattr(fake.ClaudeSDKClient, "receive_response", never_ending)
    monkeypatch.setattr(fake.ClaudeSDKClient, "interrupt", _slow_interrupt(script))

    executor = build_executor(
        git_repo, backend, commands={"unit-tests": SUCCESS_CMD},
        adapter_factory=lambda: ClaudeAgentSDKAgent(),
    )
    result = await asyncio.wait_for(
        executor.execute(ClaimedTask.model_validate(backend._claimed(task_id))), timeout=15
    )
    assert result.status is ResultStatus.CANCELED
    assert "runtime cap" in (result.error or "")
    assert script.calls.index("interrupt") < script.calls.index("disconnect")
    assert killed == [script.pid]  # best-effort tree kill used the transport's pid
    assert "task.canceled" in backend.event_types(task_id)


def _slow_interrupt(script: fake.Script):
    async def interrupt(self) -> None:
        script.calls.append("interrupt")
        self._interrupted.set()

    return interrupt


# -- through the executor: evidence over intent ------------------------------------


@pytest.mark.asyncio
async def test_successful_sdk_run_through_executor_produces_verified_diff(
    git_repo: RepoInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = fake.install(monkeypatch)
    script.messages = [fake.ResultMessage(subtype="success", result="ok")]

    # Simulate the CLI's edit: the fake "executes" nothing, so write the file ourselves.
    original_query = fake.ClaudeSDKClient.query

    async def query_and_edit(self, prompt, session_id="default"):
        await original_query(self, prompt, session_id)
        Path(self.options.cwd, "app.py").write_text("VALUE = 2\n", encoding="utf-8")

    monkeypatch.setattr(fake.ClaudeSDKClient, "query", query_and_edit)

    backend = FakeBackend()
    task_id = backend.add_task(
        instruction="bump VALUE", granted_capabilities=["read_repo", "edit_branch", "run_tests"]
    )
    executor = build_executor(
        git_repo, backend, commands={"unit-tests": SUCCESS_CMD},
        adapter_factory=lambda: ClaudeAgentSDKAgent(api_key="sk-x"),
    )
    result = await executor.execute(ClaimedTask.model_validate(backend._claimed(task_id)))
    assert result.status is ResultStatus.COMPLETED
    assert result.files_changed == ["app.py"]
    assert result.commit_created is False and result.pushed is False
    assert backend.artifacts_of_kind(task_id, "diff")
    assert "task.completed" in backend.event_types(task_id)
