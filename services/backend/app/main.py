"""FastAPI application entrypoint.

Lifespan creates the SQLite schema (WAL), ensures the blob dir exists, registers
secrets for log redaction, and mounts every router. ``GET /health`` is public.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from starlette.concurrency import run_in_threadpool

from . import __version__
from .config import get_settings
from .db import init_db
from .errors import install_error_handlers
from .logging_config import (
    client_request_id_var,
    get_logger,
    register_secret,
    setup_logging,
    task_id_var,
    trace_id_var,
)
from .ratelimit import TokenBucketLimiter
from .routers import (
    approvals,
    assistant,
    audio,
    auth,
    conversations,
    devices,
    health,
    integrations,
    me,
    projects,
    tasks,
    workers,
)
from .tasks import scheduler

log = get_logger("app")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    setup_logging(settings.log_format, settings.log_level)
    # Register configured secrets so they are masked if ever logged (PRIV-02).
    for name in ("anthropic_api_key", "openai_api_key", "elevenlabs_api_key", "apns_key_p8"):
        register_secret(getattr(settings, name, ""))
    settings.blob_path.mkdir(parents=True, exist_ok=True)
    init_db()
    # One synchronous pass before serving (crash recovery), then the loop.
    try:
        await run_in_threadpool(scheduler.run_tick, settings)
    except Exception:  # noqa: BLE001 - never block startup on a tick failure
        log.exception("initial scheduler tick failed")
    loop_task = asyncio.create_task(scheduler.scheduler_loop(settings))
    log.info("backend ready on port %s", settings.backend_port)
    try:
        yield
    finally:
        loop_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await loop_task


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="Personal AI Assistant — Orchestration API",
        version=__version__,
        lifespan=lifespan,
    )
    install_error_handlers(app)
    # Per-IP token buckets for the unauthenticated routes (BUILD_SPEC §14).
    app.state.rate_limiter = TokenBucketLimiter()

    @app.middleware("http")
    async def _bind_context(request: Request, call_next):
        trace = request.headers.get("x-request-id") or str(uuid.uuid4())
        token = trace_id_var.set(trace)
        task_tok = task_id_var.set(None)
        crid_tok = client_request_id_var.set(None)
        try:
            response = await call_next(request)
        finally:
            trace_id_var.reset(token)
            task_id_var.reset(task_tok)
            client_request_id_var.reset(crid_tok)
        response.headers["x-request-id"] = trace
        return response

    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(me.router)
    app.include_router(devices.router)
    app.include_router(workers.router)
    app.include_router(projects.router)
    app.include_router(conversations.router)
    app.include_router(assistant.router)
    app.include_router(audio.router)
    app.include_router(tasks.router)
    app.include_router(approvals.router)
    app.include_router(integrations.router)

    if settings.enable_dev_routes:
        app.include_router(auth.dev_router)

    return app


app = create_app()
