"""Tier-2 coding adapters.

``mock`` is the default (deterministic, offline). ``claude_agent_sdk`` is the real
adapter and is constructed lazily so the package import never pulls in the optional
``claude-agent-sdk`` dependency.
"""

from __future__ import annotations

from worker.adapters.base import CodingAgent, EmitFn

__all__ = ["CodingAgent", "EmitFn", "build_adapter"]


def build_adapter(
    name: str,
    *,
    model: str = "claude-opus-5-5",
    api_key: str = "",
    max_turns: int = 40,
    max_budget_usd: float = 2.0,
) -> CodingAgent:
    """Factory: return the adapter for ``CLAUDE_ADAPTER``.

    ``api_key`` is handed to the real adapter only, which passes it to the SDK via
    ``ClaudeAgentOptions(env=...)``; it never enters a prompt, log or event.
    """
    if name == "mock":
        from worker.adapters.mock import MockCodingAgent

        return MockCodingAgent()
    if name == "claude_agent_sdk":
        from worker.adapters.claude_agent_sdk import ClaudeAgentSDKAgent

        return ClaudeAgentSDKAgent(
            model=model, api_key=api_key, max_turns=max_turns, max_budget_usd=max_budget_usd
        )
    raise ValueError(f"unknown CLAUDE_ADAPTER {name!r}; expected 'mock' or 'claude_agent_sdk'")
