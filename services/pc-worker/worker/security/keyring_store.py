"""OS credential store for the worker's secrets (BUILD_SPEC §14).

With ``WORKER_SECRETS_BACKEND=keyring`` the worker reads ``WORKER_TOKEN`` and
``ANTHROPIC_API_KEY`` from the OS credential store (Windows Credential Manager, macOS
Keychain, Secret Service on Linux) through the ``keyring`` package: service
``assistant-worker``, username = the variable name. ``python -m worker.pair --write-keyring``
and ``python -m worker.rotate --write-keyring`` store the worker token there.

``keyring`` is an optional extra (``pip install -e ".[keyring]"``) and is imported lazily:
the default ``env`` backend never touches it. Values read here end up only in
:class:`worker.config.Settings`; the Phase 4 environment scrub is unaffected.
"""

from __future__ import annotations

from types import ModuleType

SERVICE_NAME = "assistant-worker"
# The only variables the keyring backend serves (everything else stays in env/.env).
KEYRING_SECRET_NAMES: tuple[str, ...] = ("WORKER_TOKEN", "ANTHROPIC_API_KEY")
SECRETS_BACKENDS: tuple[str, ...] = ("env", "keyring")

_INSTALL_HINT = (
    "the 'keyring' package is not installed; run `pip install -e \".[keyring]\"` in "
    "services/pc-worker (or set WORKER_SECRETS_BACKEND=env)"
)


class KeyringUnavailable(RuntimeError):
    """``keyring`` is missing or has no usable backend on this machine."""


def _keyring() -> ModuleType:
    try:
        import keyring  # lazy: optional extra
    except ImportError as exc:
        raise KeyringUnavailable(_INSTALL_HINT) from exc
    return keyring


def _check_name(name: str) -> None:
    if name not in KEYRING_SECRET_NAMES:
        raise ValueError(
            f"{name!r} is not a keyring-managed secret; expected one of {KEYRING_SECRET_NAMES}"
        )


def get_secret(name: str) -> str:
    """Return the stored value, or ``""`` when the store has no entry for it."""
    _check_name(name)
    kr = _keyring()
    try:
        value = kr.get_password(SERVICE_NAME, name)
    except Exception as exc:  # noqa: BLE001 - keyring.errors.* vary by backend
        raise KeyringUnavailable(
            f"could not read {name} from the OS credential store "
            f"(service {SERVICE_NAME!r}): {exc}"
        ) from exc
    return value or ""


def set_secret(name: str, value: str) -> None:
    """Store ``value`` under service ``assistant-worker`` / username ``name``."""
    _check_name(name)
    if not value:
        raise ValueError(f"refusing to store an empty {name}")
    kr = _keyring()
    try:
        kr.set_password(SERVICE_NAME, name, value)
    except Exception as exc:  # noqa: BLE001
        raise KeyringUnavailable(
            f"could not write {name} to the OS credential store "
            f"(service {SERVICE_NAME!r}): {exc}"
        ) from exc


def delete_secret(name: str) -> bool:
    """Remove the entry; returns False when there was none."""
    _check_name(name)
    kr = _keyring()
    try:
        kr.delete_password(SERVICE_NAME, name)
    except Exception as exc:  # noqa: BLE001
        if type(exc).__name__ == "PasswordDeleteError":
            return False
        raise KeyringUnavailable(
            f"could not delete {name} from the OS credential store: {exc}"
        ) from exc
    return True
