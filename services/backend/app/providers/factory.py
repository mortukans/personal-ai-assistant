"""Provider selection by config. Mock is always the safe offline default."""

from __future__ import annotations

from ..config import get_secret_store, get_settings
from .base import ChatModel, SpeechToText, TextToSpeech
from .chat import AnthropicChatModel, MockChatModel
from .stt import MockSTT, OpenAISTT
from .tts import ElevenLabsTTS, MockTTS, OpenAITTS


def get_chat_model() -> ChatModel:
    provider = get_settings().chat_provider
    if provider == "anthropic":
        return AnthropicChatModel(get_secret_store())
    return MockChatModel()


def get_stt() -> SpeechToText:
    provider = get_settings().stt_provider
    if provider == "openai":
        return OpenAISTT(get_secret_store())
    return MockSTT()


def get_tts() -> TextToSpeech:
    provider = get_settings().tts_provider
    if provider == "elevenlabs":
        return ElevenLabsTTS(get_secret_store())
    if provider == "openai":
        return OpenAITTS(get_secret_store())
    return MockTTS()
