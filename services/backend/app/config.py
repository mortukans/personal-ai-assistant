"""Application settings and the SecretStore seam.

Secrets are never read ad-hoc from the environment by business code; they go
through ``SecretStore`` so a real deployment can swap in an OS credential store
without touching call sites. For dev the store reads from settings (env/.env).
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# services/backend/
BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    backend_port: int = 8077

    db_path: str = "var/assistant.db"
    blob_dir: str = "var/blobs"

    log_format: str = "json"  # json | console
    log_level: str = "INFO"

    chat_provider: str = "mock"  # mock | anthropic
    stt_provider: str = "mock"  # mock | openai
    tts_provider: str = "mock"  # mock | elevenlabs | openai
    chat_model: str = "claude-opus-5-5"
    # Upper bound on tokens per chat completion (Anthropic adapter; §13).
    chat_max_tokens: int = 1024

    # Secrets — blank by default (offline/mock). Accessed via SecretStore.
    anthropic_api_key: str = ""
    openai_api_key: str = ""
    elevenlabs_api_key: str = ""

    lease_seconds: int = 60
    access_token_ttl: int = 3600
    refresh_token_ttl: int = 2592000
    pairing_ttl: int = 300
    approval_ttl: int = 300

    # Scheduler backstops (BUILD_SPEC §10). A task left ``queued`` longer than
    # ``queued_ttl_seconds`` expires; a claimed/running task is expired once it
    # exceeds its ``max_runtime_seconds`` plus ``runtime_grace_seconds``.
    queued_ttl_seconds: int = 86400
    runtime_grace_seconds: int = 120

    # Upper bound for one artifact upload (POST /v1/tasks/{id}/artifacts), bytes.
    # Larger bodies are rejected with 413 before anything is stored.
    artifact_max_bytes: int = 5_242_880

    # DEV ONLY: exposes POST /v1/auth/dev/bootstrap (mints credentials with no
    # pairing). Off by default; the operator CLI (python -m app.cli) is the
    # supported first-run path.
    enable_dev_routes: bool = False

    def resolve(self, value: str) -> Path:
        """Resolve a possibly-relative path under services/backend/."""
        p = Path(value)
        return p if p.is_absolute() else (BASE_DIR / p)

    @property
    def db_file(self) -> Path:
        return self.resolve(self.db_path)

    @property
    def blob_path(self) -> Path:
        return self.resolve(self.blob_dir)


class SecretStore:
    """Abstraction over secret retrieval.

    Dev implementation pulls from ``Settings`` (env/.env). A production
    implementation would back this with an OS keychain / vault. Secret VALUES
    are never logged or returned in API responses.
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def get(self, name: str) -> str | None:
        value = getattr(self._settings, name.lower(), "") or ""
        return value or None

    def require(self, name: str) -> str:
        value = self.get(name)
        if not value:
            raise RuntimeError(
                f"Secret {name!r} is not configured. Set it in the secret store / .env."
            )
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()


def get_secret_store() -> SecretStore:
    return SecretStore(get_settings())
