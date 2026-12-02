"""Chat model adapters. Default is a deterministic mock; the Anthropic adapter
is a thin real implementation that imports ``anthropic`` lazily and raises if
selected without a key."""

from __future__ import annotations

import hashlib

from ..config import SecretStore
from .base import ChatMessage, ChatReply


class MockChatModel:
    """Deterministic, offline chat model. Same input => same output."""

    name = "mock"

    async def complete(self, messages: list[ChatMessage], *, model: str) -> ChatReply:
        last_user = next(
            (m.content for m in reversed(messages) if m.role == "user"), ""
        )
        digest = hashlib.sha256(last_user.encode("utf-8")).hexdigest()[:8]
        text = f"[mock:{model}] ack({digest}): {last_user[:280]}"
        return ChatReply(text=text, model=model, provider="mock", meta={"deterministic": True})


class AnthropicChatModel:
    """Real Claude adapter (Messages API). Model default: claude-opus-5-5.

    # STUB: imports `anthropic` lazily; requires a live ANTHROPIC_API_KEY. Not
    # exercised by the offline test suite. To make real: `pip install anthropic`,
    # set ANTHROPIC_API_KEY in the secret store, and verify the model id.
    """

    name = "anthropic"

    def __init__(self, secrets: SecretStore) -> None:
        self._secrets = secrets

    async def complete(self, messages: list[ChatMessage], *, model: str) -> ChatReply:
        api_key = self._secrets.get("ANTHROPIC_API_KEY")
        if not api_key:
            raise RuntimeError(
                "AnthropicChatModel selected but ANTHROPIC_API_KEY is not configured. "
                "Use CHAT_PROVIDER=mock for offline runs."
            )
        try:
            import anthropic  # noqa: PLC0415  (lazy, optional dependency)
        except ImportError as e:  # pragma: no cover - optional dep
            raise RuntimeError("anthropic package not installed; `pip install anthropic`.") from e

        client = anthropic.AsyncAnthropic(api_key=api_key)
        system = "\n".join(m.content for m in messages if m.role == "system") or None
        turns = [
            {"role": m.role, "content": m.content}
            for m in messages
            if m.role in ("user", "assistant")
        ]
        resp = await client.messages.create(
            model=model, max_tokens=1024, system=system, messages=turns
        )
        text = "".join(
            block.text for block in resp.content if getattr(block, "type", None) == "text"
        )
        return ChatReply(text=text, model=model, provider="anthropic")
