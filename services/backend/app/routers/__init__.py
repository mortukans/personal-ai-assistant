"""FastAPI routers for every path in contracts/openapi.yaml."""

from . import (
    approvals,
    audio,
    auth,
    conversations,
    devices,
    health,
    integrations,
    projects,
    tasks,
    workers,
)

__all__ = [
    "approvals",
    "audio",
    "auth",
    "conversations",
    "devices",
    "health",
    "integrations",
    "projects",
    "tasks",
    "workers",
]
