"""Background scheduler (BUILD_SPEC §10).

Every ``lease_seconds / 2`` the loop runs one *tick*:
  1. stale-lease recovery (liveness first, destructive guard, then re-queue);
  2. expiry of ``queued`` tasks older than ``queued_ttl_seconds``;
  3. expiry of claimed/running tasks past ``max_runtime_seconds`` + grace;
  4. purge of retained audio clips older than ``audio_retention_seconds``.

Each step uses its own short-lived session and commits independently, so one
failing step never blocks the others. The loop itself never dies: every
exception is logged and the next tick runs on schedule. ``run_tick`` is a plain
function so tests can call it directly without sleeping.
"""

from __future__ import annotations

import asyncio

from sqlmodel import Session
from starlette.concurrency import run_in_threadpool

from ..audio_retention import purge_audio_clips
from ..config import Settings
from ..db import get_engine
from ..logging_config import get_logger, log_event
from . import service

log = get_logger("scheduler")


def run_tick(settings: Settings) -> dict:
    """Run one scheduler pass synchronously; returns a small report."""
    report: dict = {
        "recovered": [], "expired_queued": [], "expired_runtime": [], "purged_audio": [],
    }
    engine = get_engine()

    with Session(engine) as session:
        report["recovered"] = service.recover_stale_leases(session, settings)
        session.commit()
    with Session(engine) as session:
        report["expired_queued"] = service.expire_queued_tasks(session, settings)
        session.commit()
    with Session(engine) as session:
        report["expired_runtime"] = service.expire_overrun_tasks(session, settings)
        session.commit()
    with Session(engine) as session:
        report["purged_audio"] = purge_audio_clips(session, settings)
        session.commit()

    if any(report.values()):
        log_event(log, 20, "scheduler.tick", **{k: len(v) for k, v in report.items()})
    return report


def tick_interval(settings: Settings) -> float:
    return max(1.0, settings.lease_seconds / 2)


async def scheduler_loop(settings: Settings, *, interval: float | None = None) -> None:
    """Sleep, tick, repeat forever; log-and-continue on any exception.

    The lifespan runs one tick synchronously before serving, so the loop
    starts with a sleep.
    """
    delay = interval if interval is not None else tick_interval(settings)
    while True:
        await asyncio.sleep(delay)
        try:
            await run_in_threadpool(run_tick, settings)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - the loop must survive anything
            log.exception("scheduler tick failed; continuing")
