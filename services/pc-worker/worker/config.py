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

# services/pc-worker/ — the directory holding pyproject.toml / .env.
WORKER_DIR = Path(__file__).resolve().parent.parent


def default_spool_dir() -> Path:
    """``var/spool`` under the worker directory (gitignored via ``var/``)."""
    return WORKER_DIR / "var" / "spool"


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

    # Where results that could not be delivered (POST …/result failed after retries)
    # are spooled until the next loop iteration re-submits them (BUILD_SPEC §11).
    spool_dir: str = Field(default_factory=lambda: str(default_spool_dir()))

    # Mock adapter mode: auto = pick from instruction keywords; otherwise force one mode
    # and ignore the instruction entirely.
    mock_mode: str = "auto"  # auto | success | failure | timeout

    poll_timeout_seconds: int = 25  # sent as ?wait=<s> on next-task (server caps at 25)
    idle_pause_seconds: float = 1.0  # pause after a 204 before polling again
    heartbeat_seconds: int = 15
    # Consecutive heartbeat failures after which the running job is canceled (the
    # backend will have recovered the lease and re-queued the task by then).
    heartbeat_failures_to_cancel: int = 3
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


MOCK_MODES = ("auto", "success", "failure", "timeout")


def _parse_mock_mode(value: str) -> str:
    mode = (value or "auto").strip().lower()
    if mode not in MOCK_MODES:
        raise ValueError(f"WORKER_MOCK_MODE must be one of {', '.join(MOCK_MODES)}; got {value!r}")
    return mode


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

    def get_float(key: str, default: float) -> float:
        raw = env.get(key, "")
        try:
            return float(raw) if raw != "" else default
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
        spool_dir=get("WORKER_SPOOL_DIR") or str(default_spool_dir()),
        mock_mode=_parse_mock_mode(get("WORKER_MOCK_MODE", "auto")),
        poll_timeout_seconds=get_int("WORKER_POLL_TIMEOUT_SECONDS", 25),
        idle_pause_seconds=get_float("WORKER_IDLE_PAUSE_SECONDS", 1.0),
        heartbeat_seconds=get_int("WORKER_HEARTBEAT_SECONDS", 15),
        heartbeat_failures_to_cancel=get_int("WORKER_HEARTBEAT_FAILURES_TO_CANCEL", 3),
        max_log_bytes=get_int("WORKER_MAX_LOG_BYTES", 1_048_576),
        http_retries=get_int("WORKER_HTTP_RETRIES", 4),
    )
