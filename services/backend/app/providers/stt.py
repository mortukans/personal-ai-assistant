"""Speech-to-text adapters. Default is a deterministic mock; OpenAI adapter is a
marked stub (model gpt-transcribe)."""

from __future__ import annotations

import hashlib

from ..config import SecretStore
from .base import Transcript


class MockSTT:
    """Deterministic transcription derived from audio bytes. Offline."""

    name = "mock"

    async def transcribe(self, audio: bytes, *, locale: str | None = None) -> Transcript:
        digest = hashlib.sha256(audio).hexdigest()[:12]
        return Transcript(
            text=f"[mock transcript {digest}] (bytes={len(audio)})",
            locale=locale or "en-US",
            confidence=0.99,
        )


class OpenAISTT:
    """Real OpenAI STT (POST /v1/audio/transcriptions, model gpt-transcribe).

    # STUB: requires a live OPENAI_API_KEY and network. Returns provider JSON
    # {text, ...}. Not exercised by the offline suite. To make real: set
    # OPENAI_API_KEY in the secret store; verify model id `gpt-transcribe`.
    """

    name = "openai"
    endpoint = "https://api.openai.com/v1/audio/transcriptions"
    model = "gpt-transcribe"

    def __init__(self, secrets: SecretStore) -> None:
        self._secrets = secrets

    async def transcribe(self, audio: bytes, *, locale: str | None = None) -> Transcript:
        api_key = self._secrets.get("OPENAI_API_KEY")
        if not api_key:
            raise RuntimeError(
                "OpenAISTT selected but OPENAI_API_KEY is not configured. "
                "Use STT_PROVIDER=mock for offline runs."
            )
        import httpx  # noqa: PLC0415

        files = {"file": ("audio.m4a", audio, "audio/m4a")}
        data = {"model": self.model}
        if locale:
            data["language"] = locale.split("-")[0]
        async with httpx.AsyncClient(timeout=60) as client:
            resp = await client.post(
                self.endpoint,
                headers={"Authorization": f"Bearer {api_key}"},
                files=files,
                data=data,
            )
            resp.raise_for_status()
            body = resp.json()
        return Transcript(text=body.get("text", ""), locale=locale, confidence=None)
