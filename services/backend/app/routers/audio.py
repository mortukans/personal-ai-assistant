"""Audio: transcription (STT) and speech synthesis (TTS). Mock providers by
default so these run offline. Secrets never appear in logs or responses.

Hardening (BUILD_SPEC §14): clips over ``AUDIO_MAX_BYTES`` are a 413, content
types outside the allowlist a 415, and clips are **not stored** unless
``AUDIO_RETENTION_SECONDS`` > 0 (then they live in ``audio_clips`` until the
scheduler purges them).
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import Response
from sqlmodel import Session

from ..audio_retention import retain_clip
from ..config import Settings, get_settings
from ..db import get_session
from ..errors import payload_too_large, unsupported_media_type
from ..providers import get_stt, get_tts
from ..schemas import SpeechIn, TranscriptionOut
from ..security import DeviceContext, require_device

router = APIRouter(tags=["audio"])

AUDIO_CONTENT_TYPES = frozenset({
    "audio/m4a", "audio/mp4", "audio/x-m4a", "audio/aac", "audio/wav", "audio/x-wav",
    "audio/mpeg", "application/octet-stream",
})


def _media_type(content_type: str | None) -> str:
    return (content_type or "").split(";", 1)[0].strip().lower()


@router.post("/v1/audio/transcriptions", response_model=TranscriptionOut)
async def transcribe(
    request: Request,
    audio: UploadFile = File(...),
    locale: str | None = Form(default=None),
    ctx: DeviceContext = Depends(require_device),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> TranscriptionOut:
    cap = settings.audio_max_bytes
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > cap + 4096:
        # The multipart envelope is small; a body far over the cap is rejected unread.
        raise payload_too_large(f"Audio clip exceeds {cap} bytes")
    media = _media_type(audio.content_type)
    if media not in AUDIO_CONTENT_TYPES:
        raise unsupported_media_type(
            f"Unsupported audio content type {media or '(none)'!r}; "
            f"expected one of {', '.join(sorted(AUDIO_CONTENT_TYPES))}"
        )
    data = await audio.read(cap + 1)
    if len(data) > cap:
        raise payload_too_large(f"Audio clip exceeds {cap} bytes")

    retained = retain_clip(session, device_id=ctx.device.id, data=data, settings=settings)
    stt = get_stt()
    transcript = await stt.transcribe(data, locale=locale)
    if retained is not None:
        session.commit()
    return TranscriptionOut(
        transcript=transcript.text, locale=transcript.locale, confidence=transcript.confidence
    )


@router.post("/v1/audio/speech")
async def synthesize(
    body: SpeechIn,
    ctx: DeviceContext = Depends(require_device),
) -> Response:
    tts = get_tts()
    audio_bytes = await tts.synthesize(body.text, voice=body.voice)
    # Media type per provider: the mock returns WAV, the real providers MP3.
    return Response(content=audio_bytes, media_type=getattr(tts, "media_type", "audio/mpeg"))
