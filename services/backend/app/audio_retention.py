"""Voice-clip retention (BUILD_SPEC §14).

Default ``AUDIO_RETENTION_SECONDS=0``: a clip is transcribed from memory and is
never written to the blob store. When the retention is positive the clip is
recorded in ``audio_clips`` and the scheduler purges rows (and their blobs)
older than the retention every tick. Blobs are content-addressed, so a blob is
removed only once no remaining clip references its ``storage_key``.
"""

from __future__ import annotations

from datetime import timedelta

from sqlmodel import Session, select

from .blobs import get_blob_store
from .config import Settings
from .db import AudioClip
from .ids import iso, new_id
from .ids import now as utcnow


def retain_clip(
    session: Session, *, device_id: str, data: bytes, settings: Settings
) -> AudioClip | None:
    """Store the clip only when retention is enabled; returns the row or None."""
    if settings.audio_retention_seconds <= 0:
        return None
    key, _digest = get_blob_store().put(data, kind="audio")
    row = AudioClip(
        id=new_id(), device_id=device_id, storage_key=key, size=len(data), created_at=iso()
    )
    session.add(row)
    return row


def delete_clips(session: Session, rows: list[AudioClip]) -> list[str]:
    """Delete clip rows and any blob no longer referenced; returns the deleted ids."""
    deleted: list[str] = []
    keys: set[str] = set()
    for row in rows:
        keys.add(row.storage_key)
        session.delete(row)
        deleted.append(row.id)
    session.flush()
    store = get_blob_store()
    for key in keys:
        still_used = session.exec(
            select(AudioClip.id).where(AudioClip.storage_key == key).limit(1)
        ).first()
        if still_used is None:
            store.delete(key)
    return deleted


def purge_audio_clips(session: Session, settings: Settings) -> list[str]:
    """Scheduler step: remove clips older than the retention (no-op when 0)."""
    retention = settings.audio_retention_seconds
    if retention <= 0:
        # Retention disabled: anything retained under an earlier setting goes too.
        rows = list(session.exec(select(AudioClip)).all())
    else:
        cutoff = iso(utcnow() - timedelta(seconds=retention))
        rows = list(session.exec(select(AudioClip).where(AudioClip.created_at < cutoff)).all())
    if not rows:
        return []
    return delete_clips(session, rows)
