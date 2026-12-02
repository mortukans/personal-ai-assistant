"""Audio: transcription (STT) and speech synthesis (TTS). Mock providers by
default so these run offline. Secrets never appear in logs or responses."""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, UploadFile
from fastapi.responses import Response
from sqlmodel import Session

from ..blobs import get_blob_store
from ..db import get_session
from ..providers import get_stt, get_tts
from ..schemas import SpeechIn, TranscriptionOut
from ..security import DeviceContext, require_device

router = APIRouter(tags=["audio"])


@router.post("/v1/audio/transcriptions", response_model=TranscriptionOut)
async def transcribe(
    audio: UploadFile = File(...),
    locale: str | None = Form(default=None),
    ctx: DeviceContext = Depends(require_device),
    session: Session = Depends(get_session),
) -> TranscriptionOut:
    data = await audio.read()
    # Persist the clip to the blob store (large bytes live outside the DB).
    get_blob_store().put(data, kind="audio")
    stt = get_stt()
    transcript = await stt.transcribe(data, locale=locale)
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
    return Response(content=audio_bytes, media_type="audio/mpeg")
