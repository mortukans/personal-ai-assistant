"""Silent push (PUSH-01, BUILD_SPEC §14).

Sends carry **no job data**: ``{"aps": {"content-available": 1}}`` only. Apps
refetch authoritative state on wake. ``notify_owner`` is a hook called from the
task state machine and never raises: a push failure must never fail a task.
"""

from __future__ import annotations

from .base import PushProvider, SendResult, silent_payload
from .mock import MockPushProvider
from .service import NOTIFY_STATES, get_push_provider, notify_owner, set_push_provider

__all__ = [
    "NOTIFY_STATES",
    "MockPushProvider",
    "PushProvider",
    "SendResult",
    "get_push_provider",
    "notify_owner",
    "set_push_provider",
    "silent_payload",
]
