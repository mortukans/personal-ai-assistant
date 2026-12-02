"""Worker configuration.

Loaded from the process environment (optionally seeded from a local ``.env``).
The ``project_id``/``path_key`` -> absolute path map lives here and ONLY here:
the backend and mobile clients never supply a filesystem path (BUILD_SPEC §7).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from pydantic import BaseModel, Field

_TRUE = {"1", "true", "yes", "on"}


def load_dotenv(path: str | os.PathLike[str]) -> dict[str, str]:
    """Minimal ``.env`` parser (no external dependency).

    Returns the parsed key/value pairs. Does not mutate ``os.environ``; the caller
    decides precedence. Lines that are blank or start with ``#`` are ignored.
    """
    values: dict[str, str] = {}
    p = Path(path)
    if not p.is_file():
        return values
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :]
        key, sep, val = line.partition("=")
        if not sep:
            continue
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in {'"', "'"}:
            val = val[1:-1]
        values[key] = val
    return values


class Settings(BaseModel):
    """Resolved worker settings. Secrets are held in memory only."""

    backend_url: str = "http://localhost:8077"
    worker_token: str = ""
    worker_id: str = ""

    claude_adapter: str = "mock"  # mock | claude_agent_sdk
    claude_model: str = "claude-opus-5-5"
    anthropic_api_key: str = ""  # real adapter only; never logged, never prompted

    workspace_roots: list[str] = Field(default_factory=list)
    projects: dict[str, str] = Field(default_factory=dict)  # path_key/project_id -> abs path
    # path_key/project_id -> {command_id: argv}. The allowlist of test/build commands,
    # resolved to fixed argv lists. Never shelled out with raw text.
    project_commands: dict[str, dict[str, list[str]]] = Field(default_factory=dict)

    killswitch_file: str = ""

    poll_timeout_seconds: int = 25
    heartbeat_seconds: int = 15
    max_log_bytes: int = 1_048_576
    http_retries: int = 4

    def masked(self) -> dict[str, object]:
        """A dict safe to log: secret-bearing fields are redacted."""
        data = self.model_dump()
        for secret in ("worker_token", "anthropic_api_key"):
            data[secret] = "***" if data.get(secret) else ""
        return data


def _split_roots(value: str) -> list[str]:
    if not value:
        return []
    # Accept the OS path separator, and also a bare newline for convenience.
    parts: list[str] = []
    for chunk in value.replace("\n", os.pathsep).split(os.pathsep):
        chunk = chunk.strip()
        if chunk:
            parts.append(str(Path(chunk)))
    return parts


def _parse_projects(value: str) -> dict[str, str]:
    if not value:
        return {}
    data = json.loads(value)
    if not isinstance(data, dict):
        raise ValueError("WORKER_PROJECTS must be a JSON object")
    return {str(k): str(v) for k, v in data.items()}


def _parse_project_commands(value: str) -> dict[str, dict[str, list[str]]]:
    if not value:
        return {}
    data = json.loads(value)
    if not isinstance(data, dict):
        raise ValueError("WORKER_PROJECT_COMMANDS must be a JSON object")
    out: dict[str, dict[str, list[str]]] = {}
    for key, cmds in data.items():
        if not isinstance(cmds, dict):
            raise ValueError("each project's commands must be an object of command_id -> argv")
        out[str(key)] = {
            str(cid): [str(a) for a in argv] for cid, argv in cmds.items()
        }
    return out


def load_settings(
    environ: dict[str, str] | None = None,
    dotenv_path: str | os.PathLike[str] | None = ".env",
) -> Settings:
    """Build :class:`Settings` from environment, with an optional ``.env`` fallback.

    Real process environment wins over ``.env`` values.
    """
    env: dict[str, str] = {}
    if dotenv_path is not None:
        env.update(load_dotenv(dotenv_path))
    env.update(environ if environ is not None else os.environ)

    def get(key: str, default: str = "") -> str:
        return env.get(key, default)

    def get_int(key: str, default: int) -> int:
        raw = env.get(key, "")
        try:
            return int(raw) if raw != "" else default
        except ValueError:
            return default

    return Settings(
        backend_url=get("BACKEND_URL", "http://localhost:8077").rstrip("/"),
        worker_token=get("WORKER_TOKEN"),
        worker_id=get("WORKER_ID"),
        claude_adapter=get("CLAUDE_ADAPTER", "mock") or "mock",
        claude_model=get("CLAUDE_MODEL", "claude-opus-5-5") or "claude-opus-5-5",
        anthropic_api_key=get("ANTHROPIC_API_KEY"),
        workspace_roots=_split_roots(get("WORKSPACE_ROOTS")),
        projects=_parse_projects(get("WORKER_PROJECTS")),
        project_commands=_parse_project_commands(get("WORKER_PROJECT_COMMANDS")),
        killswitch_file=get("WORKER_KILLSWITCH_FILE"),
        poll_timeout_seconds=get_int("WORKER_POLL_TIMEOUT_SECONDS", 25),
        heartbeat_seconds=get_int("WORKER_HEARTBEAT_SECONDS", 15),
        max_log_bytes=get_int("WORKER_MAX_LOG_BYTES", 1_048_576),
        http_retries=get_int("WORKER_HTTP_RETRIES", 4),
    )
