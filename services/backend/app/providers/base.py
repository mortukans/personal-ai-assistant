"""Provider adapter interfaces.

Claude has no native audio: STT and TTS are separate providers and Claude sits
strictly text-to-text (see contracts/RESEARCH_FACTS.md). Secrets used by real
adapters come from the SecretStore and are never logged or returned.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable


@dataclass
class ChatMessage:
    role: str  # 'user' | 'assistant' | 'system'
    content: str


@dataclass
class Transcript:
    text: str
    locale: str | None = None
    confidence: float | None = None


@dataclass
class ChatReply:
    text: str
    model: str
    provider: str
    meta: dict = field(default_factory=dict)


@runtime_checkable
class ChatModel(Protocol):
    name: str

    async def complete(self, messages: list[ChatMessage], *, model: str) -> ChatReply: ...


@runtime_checkable
class SpeechToText(Protocol):
    name: str

    async def transcribe(self, audio: bytes, *, locale: str | None = None) -> Transcript: ...


@runtime_checkable
class TextToSpeech(Protocol):
    name: str
    media_type: str  # audio/wav (mock) | audio/mpeg (real providers)

    async def synthesize(self, text: str, *, voice: str | None = None) -> bytes: ...
