"""A fake ``claude_agent_sdk`` module for tests (installed into ``sys.modules``).

Mirrors the verified public surface the adapter uses: ``ClaudeAgentOptions``,
``ClaudeSDKClient`` (async context manager, ``query``, ``receive_response``,
``interrupt``, ``disconnect``), ``HookMatcher``, ``ResultMessage``, ``AssistantMessage``,
``ToolUseBlock``, ``TextBlock``. The client replays a script of messages and, like the
real CLI, runs the registered ``PreToolUse`` hooks for every ``ToolUseBlock`` before
"executing" it, recording each decision. Nothing here talks to a network.
"""

from __future__ import annotations

import asyncio
import types
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any


@dataclass
class ClaudeAgentOptions:
    tools: list[str] | None = None
    allowed_tools: list[str] = field(default_factory=list)
    disallowed_tools: list[str] = field(default_factory=list)
    system_prompt: Any = None
    permission_mode: str | None = None
    model: str | None = None
    cwd: str | None = None
    env: dict[str, str] = field(default_factory=dict)
    max_turns: int | None = None
    max_budget_usd: float | None = None
    setting_sources: list[str] | None = None
    hooks: dict[str, list[Any]] | None = None


@dataclass
class HookMatcher:
    matcher: str | None = None
    hooks: list[Callable[..., Any]] = field(default_factory=list)
    timeout: float | None = None


@dataclass
class TextBlock:
    text: str


@dataclass
class ToolUseBlock:
    id: str
    name: str
    input: dict[str, Any]


@dataclass
class AssistantMessage:
    content: list[Any]
    model: str = "fake"


@dataclass
class ResultMessage:
    subtype: str
    duration_ms: int = 0
    duration_api_ms: int = 0
    is_error: bool = False
    num_turns: int = 1
    session_id: str = "s"
    result: str | None = None
    total_cost_usd: float | None = None


class _FakeProcess:
    def __init__(self, pid: int) -> None:
        self.pid = pid


class _FakeTransport:
    def __init__(self, pid: int) -> None:
        self._process = _FakeProcess(pid)


@dataclass
class Script:
    """What the fake client will do for the next run."""

    messages: list[Any] = field(default_factory=list)
    # When set, receive_response() waits for interrupt() before yielding the final
    # ResultMessage(error_during_execution) — like a real interrupted turn.
    hang_until_interrupt: bool = False
    # Calls observed, in order: "connect", "query", "interrupt", "disconnect".
    calls: list[str] = field(default_factory=list)
    hook_decisions: list[tuple[str, str, str]] = field(default_factory=list)  # (tool, decision, reason)
    last_options: ClaudeAgentOptions | None = None
    pid: int = 424242


class ClaudeSDKClient:
    script: Script = Script()  # replaced per test

    def __init__(self, options: ClaudeAgentOptions | None = None, transport: Any = None) -> None:
        self.options = options or ClaudeAgentOptions()
        self._transport = _FakeTransport(self.script.pid)
        self._interrupted = asyncio.Event()
        self._connected = False
        self.script.last_options = self.options

    async def __aenter__(self) -> ClaudeSDKClient:
        await self.connect()
        return self

    async def __aexit__(self, *exc: object) -> bool:
        await self.disconnect()
        return False

    async def connect(self, prompt: Any = None) -> None:
        self._connected = True
        self.script.calls.append("connect")

    async def query(self, prompt: Any, session_id: str = "default") -> None:
        assert self._connected, "query() before connect()"
        self.script.calls.append("query")

    async def interrupt(self) -> None:
        assert self._connected, "interrupt() after disconnect()"
        self.script.calls.append("interrupt")
        self._interrupted.set()

    async def disconnect(self) -> None:
        self.script.calls.append("disconnect")
        self._connected = False
        self._transport = None

    async def _run_hooks(self, block: ToolUseBlock) -> bool:
        """Run PreToolUse hooks like the CLI would; return whether the tool "ran"."""
        hooks = (self.options.hooks or {}).get("PreToolUse", [])
        decision, reason = "allow", "no hook decision"
        for matcher in hooks:
            for cb in matcher.hooks:
                out = await cb(
                    {
                        "hook_event_name": "PreToolUse",
                        "tool_name": block.name,
                        "tool_input": block.input,
                        "session_id": "s",
                        "cwd": self.options.cwd,
                    },
                    block.id,
                    {"signal": None},
                )
                spec = (out or {}).get("hookSpecificOutput") or {}
                if spec.get("permissionDecision") == "deny":
                    decision, reason = "deny", spec.get("permissionDecisionReason", "")
                elif spec.get("permissionDecision") == "allow" and decision != "deny":
                    decision, reason = "allow", spec.get("permissionDecisionReason", "")
        self.script.hook_decisions.append((block.name, decision, reason))
        return decision == "allow"

    async def receive_response(self) -> AsyncIterator[Any]:
        for message in self.script.messages:
            if isinstance(message, AssistantMessage):
                for block in message.content:
                    if isinstance(block, ToolUseBlock):
                        await self._run_hooks(block)
            yield message
        if self.script.hang_until_interrupt:
            await self._interrupted.wait()
            yield ResultMessage(subtype="error_during_execution", is_error=True)


def install(monkeypatch: Any, script: Script | None = None) -> Script:
    """Put the fake module into ``sys.modules`` as ``claude_agent_sdk`` and return its script."""
    script = script or Script()
    ClaudeSDKClient.script = script
    module = types.ModuleType("claude_agent_sdk")
    for name, obj in {
        "ClaudeAgentOptions": ClaudeAgentOptions,
        "ClaudeSDKClient": ClaudeSDKClient,
        "HookMatcher": HookMatcher,
        "ResultMessage": ResultMessage,
        "AssistantMessage": AssistantMessage,
        "ToolUseBlock": ToolUseBlock,
        "TextBlock": TextBlock,
    }.items():
        setattr(module, name, obj)
    monkeypatch.setitem(__import__("sys").modules, "claude_agent_sdk", module)
    return script
