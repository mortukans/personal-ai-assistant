"""Tier-2 coding adapters.

``mock`` is the default (deterministic, offline). ``claude_agent_sdk`` is the real
adapter and is constructed lazily so the package import never pulls in the optional
``claude-agent-sdk`` dependency.
"""

from __future__ import annotations

from worker.adapters.base import CodingAgent, EmitFn

__all__ = ["CodingAgent", "EmitFn", "build_adapter"]


def build_adapter(name: str, *, model: str = "claude-opus-5-5") -> CodingAgent:
    """Factory: return the adapter for ``CLAUDE_ADAPTER``."""
    if name == "mock":
        from worker.adapters.mock import MockCodingAgent

        return MockCodingAgent()
    if name == "claude_agent_sdk":
        from worker.adapters.claude_agent_sdk import ClaudeAgentSDKAgent

        return ClaudeAgentSDKAgent(model=model)
    raise ValueError(f"unknown CLAUDE_ADAPTER {name!r}; expected 'mock' or 'claude_agent_sdk'")
