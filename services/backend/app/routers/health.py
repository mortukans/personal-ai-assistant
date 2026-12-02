"""GET /health — liveness/readiness."""

from __future__ import annotations

from fastapi import APIRouter

from .. import __version__
from ..ids import iso
from ..schemas import Health

router = APIRouter(tags=["health"])


@router.get("/health", response_model=Health)
def health() -> Health:
    return Health(status="ok", version=__version__, time=iso())
