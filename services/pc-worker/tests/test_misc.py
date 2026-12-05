"""Misc units: kill switch, adapter factory, SDK lazy import, config loading."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from worker.adapters import build_adapter
from worker.adapters.claude_agent_sdk import ClaudeAgentSDKAgent
from worker.adapters.mock import MockCodingAgent, detect_mode
from worker.config import load_settings
from worker.security.killswitch import KillSwitch


def test_detect_mode() -> None:
    """auto mode: only a LEADING [mock:...] tag selects failure/timeout (BUILD_SPEC §14)."""
    assert detect_mode("[mock:timeout] please wait") == "timeout"
    assert detect_mode("[mock:failure] make the change") == "failure"
    assert detect_mode("  [MOCK:Failure] leading whitespace, any case") == "failure"
    assert detect_mode("[mock:success] explicit success") == "success"
    assert detect_mode("implement feature") == "success"
    # Plain words never change behaviour any more.
    assert detect_mode("please make it timeout") == "success"
    assert detect_mode("this should fail, it hangs") == "success"
    assert detect_mode("fix the failing test") == "success"
    # A tag that is not at the start does not count.
    assert detect_mode("do it [mock:failure]") == "success"
    assert detect_mode("", explicit=None) == "success"
    # WORKER_MOCK_MODE=failure|timeout still forces, tag or not.
    assert detect_mode("implement feature", explicit="failure") == "failure"
    assert detect_mode("[mock:failure] x", explicit="timeout") == "timeout"
    assert detect_mode("[mock:timeout] x", explicit="success") == "success"


def test_build_adapter() -> None:
    assert isinstance(build_adapter("mock"), MockCodingAgent)
    assert isinstance(build_adapter("claude_agent_sdk"), ClaudeAgentSDKAgent)
    with pytest.raises(ValueError):
        build_adapter("nope")


def test_killswitch_env(monkeypatch: pytest.MonkeyPatch) -> None:
    ks = KillSwitch()
    assert not ks.engaged({})
    assert ks.engaged({"WORKER_KILLSWITCH": "1"})


def test_killswitch_file(tmp_path: Path) -> None:
    stop = tmp_path / "STOP"
    ks = KillSwitch(file_path=str(stop))
    assert not ks.engaged({})
    stop.write_text("x", encoding="utf-8")
    assert ks.engaged({})


@pytest.mark.asyncio
async def test_sdk_adapter_without_package_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real adapter imports lazily; absent the package it fails with a clear message."""
    monkeypatch.setitem(sys.modules, "claude_agent_sdk", None)  # force ImportError
    agent = ClaudeAgentSDKAgent()

    class _Job:
        task_id = "t"
        instruction = "x"

    class _Policy:
        allowed_commands: dict = {}

        def allows(self, _cap: object) -> bool:
            return False

    with pytest.raises(RuntimeError, match="claude_agent_sdk is not installed"):
        await agent.run(_Job(), _Policy(), lambda e: _noop())  # type: ignore[arg-type]


async def _noop() -> None:
    return None


def test_config_new_phase2_settings() -> None:
    settings = load_settings(
        environ={
            "WORKER_MOCK_MODE": "Failure",
            "WORKER_IDLE_PAUSE_SECONDS": "0.25",
            "WORKER_HEARTBEAT_FAILURES_TO_CANCEL": "5",
        },
        dotenv_path=None,
    )
    assert settings.mock_mode == "failure"
    assert settings.idle_pause_seconds == 0.25
    assert settings.heartbeat_failures_to_cancel == 5
    defaults = load_settings(environ={}, dotenv_path=None)
    assert defaults.mock_mode == "auto"
    assert defaults.idle_pause_seconds == 1.0
    assert defaults.heartbeat_failures_to_cancel == 3
    with pytest.raises(ValueError):
        load_settings(environ={"WORKER_MOCK_MODE": "random"}, dotenv_path=None)


def test_config_masks_secrets() -> None:
    settings = load_settings(
        environ={
            "WORKER_TOKEN": "supersecret",
            "ANTHROPIC_API_KEY": "sk-abc",
            "WORKSPACE_ROOTS": "",
        },
        dotenv_path=None,
    )
    masked = settings.masked()
    assert masked["worker_token"] == "***"
    assert masked["anthropic_api_key"] == "***"
    assert "supersecret" not in str(masked)
    assert "sk-abc" not in str(masked)
