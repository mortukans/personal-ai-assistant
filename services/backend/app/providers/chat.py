"""Chat model adapters. Default is a deterministic mock; the Anthropic adapter
is a thin real implementation that imports ``anthropic`` lazily and raises if
selected without a key."""

from __future__ import annotations

import hashlib
import json
import re

from ..config import SecretStore, get_settings
from .base import ChatMessage, ChatReply

# The intent prompt (app.assistant.intent) starts its system message with this
# marker and carries the owner's projects on a "Projects (JSON): [...]" line.
INTENT_PROMPT_MARKER = "[[assistant-intent/v1]]"
_PROJECTS_LINE_RE = re.compile(r"^Projects \(JSON\): (.*)$", re.MULTILINE)

# BUILD_SPEC §13 — the mock's deterministic intent heuristic.
_WORK_VERB_RE = re.compile(
    r"\b(run tests|test|fix|implement|add|change|refactor|update|build)\b", re.IGNORECASE
)
_EDIT_VERBS = {"fix", "implement", "add", "change", "refactor", "update"}
_TEST_VERBS = {"run tests", "test"}
_BUILD_VERBS = {"build"}


def mock_intent(text: str, projects: list[dict]) -> dict:
    """Deterministic intent for the mock provider (§13).

    Text that contains a project name (case-insensitive) AND a work verb → a task
    for that project with ``[read_repo, edit_branch, run_tests]`` as the base;
    ``fix|implement|add|change|refactor|update`` add ``edit_branch``,
    ``run tests|test`` add ``run_tests`` and ``build`` adds ``run_build``.
    Otherwise an answer ``"[mock] <text>"``.
    """
    lowered = text.casefold()
    verbs = {m.group(1).casefold() for m in _WORK_VERB_RE.finditer(text)}
    named = None
    for p in projects:
        name = str(p.get("name", ""))
        if name and name.casefold() in lowered:
            # Prefer the longest matching name ("demo api" over "demo").
            if named is None or len(name) > len(named["name"]):
                named = {"name": name, "id": p.get("id")}
    if named is not None and verbs:
        caps = ["read_repo", "edit_branch", "run_tests"]
        if verbs & _EDIT_VERBS and "edit_branch" not in caps:
            caps.append("edit_branch")
        if verbs & _TEST_VERBS and "run_tests" not in caps:
            caps.append("run_tests")
        if verbs & _BUILD_VERBS:
            caps.append("run_build")
        return {
            "kind": "task",
            "answer": "",
            "task": {"project": named["name"], "instruction": text.strip(), "capabilities": caps},
            "reason": f"[mock] names project {named['name']!r} with verb(s) {sorted(verbs)}",
        }
    return {"kind": "answer", "answer": f"[mock] {text.strip()}", "task": None}


class MockChatModel:
    """Deterministic, offline chat model. Same input => same output.

    When it sees the intent prompt it answers with the §13 heuristic as JSON, so
    the same parsing path as the real provider is exercised.
    """

    name = "mock"

    async def complete(self, messages: list[ChatMessage], *, model: str) -> ChatReply:
        last_user = next(
            (m.content for m in reversed(messages) if m.role == "user"), ""
        )
        system = "\n".join(m.content for m in messages if m.role == "system")
        if INTENT_PROMPT_MARKER in system:
            projects: list[dict] = []
            m = _PROJECTS_LINE_RE.search(system)
            if m:
                try:
                    loaded = json.loads(m.group(1))
                    projects = [p for p in loaded if isinstance(p, dict)]
                except (json.JSONDecodeError, TypeError):
                    projects = []
            text = json.dumps(mock_intent(last_user, projects))
            return ChatReply(text=text, model=model, provider="mock", meta={"deterministic": True})
        digest = hashlib.sha256(last_user.encode("utf-8")).hexdigest()[:8]
        text = f"[mock:{model}] ack({digest}): {last_user[:280]}"
        return ChatReply(text=text, model=model, provider="mock", meta={"deterministic": True})


class AnthropicChatModel:
    """Real Claude adapter (Messages API). Model default: claude-opus-5-5.

    Imports ``anthropic`` lazily and requires a live ANTHROPIC_API_KEY. Not
    exercised against the network by the test suite (a fake module stands in).
    ``system`` is OMITTED when there is no system message (the API rejects
    ``null``); ``max_tokens`` comes from ``CHAT_MAX_TOKENS`` (§13).
    """

    name = "anthropic"

    def __init__(self, secrets: SecretStore, *, max_tokens: int | None = None) -> None:
        self._secrets = secrets
        self._max_tokens = max_tokens if max_tokens is not None else get_settings().chat_max_tokens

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
        kwargs = self.build_request(messages, model=model, max_tokens=self._max_tokens)
        resp = await client.messages.create(**kwargs)
        text = "".join(
            block.text for block in resp.content if getattr(block, "type", None) == "text"
        )
        return ChatReply(text=text, model=model, provider="anthropic")

    @staticmethod
    def build_request(messages: list[ChatMessage], *, model: str, max_tokens: int) -> dict:
        """The ``messages.create`` kwargs: no ``system`` key unless one was given."""
        system = "\n".join(m.content for m in messages if m.role == "system")
        turns = [
            {"role": m.role, "content": m.content}
            for m in messages
            if m.role in ("user", "assistant")
        ]
        kwargs: dict = {"model": model, "max_tokens": max_tokens, "messages": turns}
        if system:
            kwargs["system"] = system
        return kwargs
