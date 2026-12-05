"""Policy authority: capability->risk mapping, grants, and scoped approvals."""

from .engine import (
    APPROVAL_REQUIRED,
    CAPABILITY_RISK,
    create_approval,
    decide_approval,
    grant_capabilities,
    is_pending,
    last_approval_for_task,
    list_approvals_for_owner,
    pending_approval_for_task,
    requires_fresh_approval,
    risk_for_capabilities,
)

__all__ = [
    "APPROVAL_REQUIRED",
    "CAPABILITY_RISK",
    "create_approval",
    "decide_approval",
    "grant_capabilities",
    "is_pending",
    "last_approval_for_task",
    "list_approvals_for_owner",
    "pending_approval_for_task",
    "requires_fresh_approval",
    "risk_for_capabilities",
]
