"""Shared serialization helpers for routers."""

from __future__ import annotations

import json

from ..db import Task
from ..schemas import TaskOut


def caps(raw: str | None) -> list[str]:
    return json.loads(raw) if raw else []


def task_out(task: Task) -> TaskOut:
    return TaskOut(
        id=task.id,
        task_type=task.type,
        state=task.state,
        project_id=task.project_id,
        worker_id=task.worker_id,
        instruction=task.instruction or "",
        requested_capabilities=caps(task.requested_capabilities),
        created_at=task.created_at,
        updated_at=task.updated_at,
    )
