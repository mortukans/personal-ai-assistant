"""Security primitives: path validation, command allowlist, secret exclusion, kill switch.

These enforce the BUILD_SPEC §7 invariants. Repo content is treated as untrusted
(possible prompt injection) and never widens any of these controls.
"""

from worker.security.allowlist import (
    CommandAllowlist,
    CommandNotAllowed,
    GitAllowlist,
    GitCommandNotAllowed,
)
from worker.security.killswitch import KillSwitch
from worker.security.paths import PathPolicyError, resolve_within_roots, validate_within_roots
from worker.security.secrets import (
    DEFAULT_SECRET_GLOBS,
    SecretAccessDenied,
    SecretsPolicy,
    is_secret_env_name,
    scrub_secret_env,
)

__all__ = [
    "is_secret_env_name",
    "scrub_secret_env",
    "CommandAllowlist",
    "CommandNotAllowed",
    "GitAllowlist",
    "GitCommandNotAllowed",
    "KillSwitch",
    "PathPolicyError",
    "resolve_within_roots",
    "validate_within_roots",
    "DEFAULT_SECRET_GLOBS",
    "SecretAccessDenied",
    "SecretsPolicy",
]
