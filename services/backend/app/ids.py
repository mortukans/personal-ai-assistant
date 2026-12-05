"""ID and timestamp helpers.

IDs: lowercase uuid4 strings. Timestamps: ISO-8601 UTC with a trailing 'Z'.
"""

from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import UTC, datetime, timedelta


def new_id() -> str:
    """Lowercase uuid4 string."""
    return str(uuid.uuid4())


def now() -> datetime:
    return datetime.now(UTC)


def iso(dt: datetime | None = None) -> str:
    """ISO-8601 UTC with 'Z'."""
    dt = dt or now()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def iso_in(seconds: int) -> str:
    return iso(now() + timedelta(seconds=seconds))


def parse_iso(value: str) -> datetime:
    """Parse an ISO-8601 UTC timestamp (accepts trailing 'Z')."""
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def is_past(value: str) -> bool:
    return parse_iso(value) < now()


def opaque_token(nbytes: int = 32) -> str:
    """Opaque, URL-safe random token (NOT a JWT). Dev + prototype credentials."""
    return secrets.token_urlsafe(nbytes)


def token_hash(token: str) -> str:
    """Stable hash for storing/looking up tokens. Raw tokens are never stored."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def nonce() -> str:
    return secrets.token_urlsafe(16)


def pairing_code() -> str:
    """Human-shaped device pairing code: ``xxxx-xxxx-xxxx`` lowercase hex."""
    return "-".join(secrets.token_hex(2) for _ in range(3))


def pairing_challenge() -> str:
    """Worker pairing challenge: 32 lowercase hex chars (case-insensitive input)."""
    return secrets.token_hex(16)


def normalize_code(value: str) -> str:
    """Codes/challenges are case-insensitive: strip + lowercase user input."""
    return value.strip().lower()


def action_hash(canonical: str) -> str:
    """Hash of the exact action/command string shown to the approver."""
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
