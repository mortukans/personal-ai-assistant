"""Provider adapters (chat / STT / TTS). Mock is the default and runs offline."""

from .base import ChatMessage, ChatModel, ChatReply, SpeechToText, TextToSpeech, Transcript
from .factory import get_chat_model, get_stt, get_tts

__all__ = [
    "ChatMessage",
    "ChatModel",
    "ChatReply",
    "SpeechToText",
    "TextToSpeech",
    "Transcript",
    "get_chat_model",
    "get_stt",
    "get_tts",
]
