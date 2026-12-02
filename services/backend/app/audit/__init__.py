"""Append-only audit log writer with secret redaction."""

from .writer import record_audit

__all__ = ["record_audit"]
