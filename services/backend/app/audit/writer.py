"""Append-only writer for the ``audit_events`` table.

Audit rows are never updated or deleted by the app. ``detail`` is JSON and is
redacted before storage so secrets never land in the audit trail.
"""

from __future__ import annotations

import json
from typing import Any

from sqlmodel import Session

from ..db import AuditEvent
from ..ids import iso, new_id
from ..logging_config import redact


def record_audit(
    session: Session,
    *,
    action: str,
    outcome: str,
    actor_id: str | None = None,
    resource_id: str | None = None,
    detail: dict[str, Any] | None = None,
) -> AuditEvent:
    safe_detail = redact(json.dumps(detail, default=str)) if detail else None
    row = AuditEvent(
        id=new_id(),
        actor_id=actor_id,
        action=action,
        resource_id=resource_id,
        outcome=outcome,
        recorded_at=iso(),
        detail=safe_detail,
    )
    session.add(row)
    return row
