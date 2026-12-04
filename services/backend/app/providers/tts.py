"""Text-to-speech adapters. Default is a deterministic mock (synthetic WAV);
ElevenLabs and OpenAI adapters are marked stubs."""

from __future__ import annotations

import hashlib
import math
import struct

from ..config import SecretStore


def _tone_wav(seed: bytes, *, seconds: float = 0.25, rate: int = 16000) -> bytes:
    """Produce a tiny deterministic 16kHz mono WAV from a seed. Offline, no deps."""
    freq = 220 + (int.from_bytes(hashlib.sha256(seed).digest()[:2], "big") % 440)
    n = int(rate * seconds)
    frames = b"".join(
        struct.pack("<h", int(12000 * math.sin(2 * math.pi * freq * i / rate)))
        for i in range(n)
    )
    data_size = len(frames)
    header = b"RIFF" + struct.pack("<I", 36 + data_size) + b"WAVE"
    header += b"fmt " + struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16)
    header += b"data" + struct.pack("<I", data_size)
    return header + frames


class MockTTS:
    """Deterministic synthetic audio. Offline."""

    name = "mock"
    media_type = "audio/wav"

    async def synthesize(self, text: str, *, voice: str | None = None) -> bytes:
        return _tone_wav((text + (voice or "")).encode("utf-8"))


class ElevenLabsTTS:
    """Real ElevenLabs TTS (POST /v1/text-to-speech/{voice_id}).

    # STUB: requires ELEVENLABS_API_KEY and network. Default model
    # eleven_multilingual_v2, output mp3_44100_128. Not exercised offline.
    # To make real: set ELEVENLABS_API_KEY; pick a valid voice_id.
    """

    name = "elevenlabs"
    media_type = "audio/mpeg"
    base = "https://api.elevenlabs.io/v1/text-to-speech"
    default_voice = "21m00Tcm4TlvDq8ikWAM"
    model_id = "eleven_multilingual_v2"

    def __init__(self, secrets: SecretStore) -> None:
        self._secrets = secrets

    async def synthesize(self, text: str, *, voice: str | None = None) -> bytes:
        api_key = self._secrets.get("ELEVENLABS_API_KEY")
        if not api_key:
            raise RuntimeError(
                "ElevenLabsTTS selected but ELEVENLABS_API_KEY is not configured. "
                "Use TTS_PROVIDER=mock for offline runs."
            )
        import httpx  # noqa: PLC0415

        voice_id = voice or self.default_voice
        async with httpx.AsyncClient(timeout=60) as client:
            resp = await client.post(
                f"{self.base}/{voice_id}?output_format=mp3_44100_128",
                headers={"xi-api-key": api_key, "accept": "audio/mpeg"},
                json={"text": text, "model_id": self.model_id},
            )
            resp.raise_for_status()
            return resp.content


class OpenAITTS:
    """Real OpenAI TTS (POST /v1/audio/speech).

    # STUB: requires OPENAI_API_KEY and network. Current OpenAI TTS models are on
    # a deprecation path (see RESEARCH_FACTS.md); ElevenLabs is the forward
    # default. Not exercised offline.
    """

    name = "openai"
    media_type = "audio/mpeg"
    endpoint = "https://api.openai.com/v1/audio/speech"
    model = "gpt-4o-mini-tts"

    def __init__(self, secrets: SecretStore) -> None:
        self._secrets = secrets

    async def synthesize(self, text: str, *, voice: str | None = None) -> bytes:
        api_key = self._secrets.get("OPENAI_API_KEY")
        if not api_key:
            raise RuntimeError(
                "OpenAITTS selected but OPENAI_API_KEY is not configured. "
                "Use TTS_PROVIDER=mock for offline runs."
            )
        import httpx  # noqa: PLC0415

        async with httpx.AsyncClient(timeout=60) as client:
            resp = await client.post(
                self.endpoint,
                headers={"Authorization": f"Bearer {api_key}"},
                json={"model": self.model, "input": text, "voice": voice or "marin"},
            )
            resp.raise_for_status()
            return resp.content
