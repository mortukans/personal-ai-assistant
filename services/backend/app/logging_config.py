"""Structured JSON logging with secret redaction.

Every log line carries ``trace_id``/``task_id``/``client_request_id`` when they
are bound to the current request (via contextvars). A redaction filter runs on
EVERY record so that bearer tokens, API keys, and other secrets can never reach
the logs (PRIV-02).
"""

from __future__ import annotations

import contextvars
import json
import logging
import re
from typing import Any

# Request-scoped context.
trace_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar("trace_id", default=None)
task_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar("task_id", default=None)
client_request_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "client_request_id", default=None
)

# Secrets we register at runtime so even accidental interpolation is masked.
_known_secrets: set[str] = set()

_REDACTIONS = [
    # Authorization: Bearer <token>
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9\-._~+/]+=*"), r"\1[REDACTED]"),
    # Common key patterns in free text, e.g. "token=abc", "api_key: abc"
    (
        re.compile(r"(?i)(access_token|refresh_token|worker_token|api[_-]?key|secret|password)"
                   r"([\"']?\s*[:=]\s*[\"']?)([^\s\"',}]+)"),
        r"\1\2[REDACTED]",
    ),
    # Provider key prefixes (sk-..., anthropic/elevenlabs style)
    (re.compile(r"\bsk-[A-Za-z0-9\-_]{8,}"), "[REDACTED]"),
]

_MASK = "[REDACTED]"


def register_secret(value: str | None) -> None:
    """Register a live secret value so it is masked if it ever reaches a log."""
    if value and len(value) >= 6:
        _known_secrets.add(value)


def redact(text: str) -> str:
    if not text:
        return text
    for secret in _known_secrets:
        if secret in text:
            text = text.replace(secret, _MASK)
    for pattern, repl in _REDACTIONS:
        text = pattern.sub(repl, text)
    return text


class RedactionFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:  # noqa: A003
        try:
            msg = record.getMessage()
        except Exception:
            msg = str(record.msg)
        record.msg = redact(msg)
        record.args = ()
        # Redact string values in structured extras too.
        extra = getattr(record, "extra_fields", None)
        if isinstance(extra, dict):
            record.extra_fields = {
                k: (redact(v) if isinstance(v, str) else v) for k, v in extra.items()
            }
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "trace_id": trace_id_var.get(),
            "task_id": task_id_var.get(),
            "client_request_id": client_request_id_var.get(),
        }
        extra = getattr(record, "extra_fields", None)
        if isinstance(extra, dict):
            payload.update(extra)
        if record.exc_info:
            payload["exc"] = redact(self.formatException(record.exc_info))
        return redact(json.dumps(payload, default=str))


def setup_logging(log_format: str = "json", level: str = "INFO") -> None:
    root = logging.getLogger()
    root.setLevel(level.upper())
    for h in list(root.handlers):
        root.removeHandler(h)
    handler = logging.StreamHandler()
    handler.addFilter(RedactionFilter())
    if log_format == "json":
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
        )
    root.addHandler(handler)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)


def log_event(logger: logging.Logger, level: int, message: str, **fields: Any) -> None:
    """Log with structured extra fields (values are redacted by the filter)."""
    logger.log(level, message, extra={"extra_fields": fields})
