"""Database engine, session, and SQLModel models for every canonical table.

Backed by SQLite in WAL mode. The schema mirrors docs/DATA_MODEL.sql and is kept
PostgreSQL-portable: UUID PKs as TEXT, timestamps as ISO-8601 TEXT, JSON as TEXT.
Large blobs live outside the DB under var/blobs/ (see app.blobs.store).
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from sqlalchemy import UniqueConstraint, event
from sqlalchemy.engine import Engine
from sqlmodel import Field, Session, SQLModel, create_engine

from .config import Settings, get_settings

# ---------------------------------------------------------------------------
# Models (one per table in docs/DATA_MODEL.sql)
# ---------------------------------------------------------------------------


class User(SQLModel, table=True):
    __tablename__ = "users"
    id: str = Field(primary_key=True)
    identity_provider: str | None = None  # 'apple' | 'local'
    subject: str | None = None
    created_at: str


class Device(SQLModel, table=True):
    __tablename__ = "devices"
    id: str = Field(primary_key=True)
    user_id: str = Field(foreign_key="users.id", index=True)
    type: str  # 'iphone' | 'watch'
    name: str | None = None
    public_key: str | None = None
    last_seen_at: str | None = None
    revoked_at: str | None = None
    # Phase 6 (PUSH-01): silent-push registration. The token is a device
    # address, never a credential, but it is still excluded from exports.
    push_token: str | None = None
    push_platform: str | None = None  # 'ios' | 'watchos'
    push_environment: str | None = None  # 'sandbox' | 'production'
    push_updated_at: str | None = None


class DeviceSession(SQLModel, table=True):
    __tablename__ = "device_sessions"
    id: str = Field(primary_key=True)
    device_id: str = Field(foreign_key="devices.id", index=True)
    access_token_hash: str
    refresh_token_hash: str
    expires_at: str
    revoked_at: str | None = None
    # Phase 6: refresh-token lifetime and reuse detection (BUILD_SPEC §14).
    refresh_expires_at: str | None = None
    previous_refresh_hash: str | None = None


class PairingCode(SQLModel, table=True):
    __tablename__ = "pairing_codes"
    code: str = Field(primary_key=True)
    user_id: str = Field(foreign_key="users.id")
    kind: str  # 'device' | 'worker'
    expires_at: str
    consumed_at: str | None = None


class Worker(SQLModel, table=True):
    __tablename__ = "workers"
    id: str = Field(primary_key=True)
    user_id: str = Field(foreign_key="users.id", index=True)
    name: str | None = None
    platform: str | None = None
    capabilities: str | None = None  # JSON array
    token_hash: str | None = None
    last_heartbeat: str | None = None
    revoked_at: str | None = None
    # Phase 6: token rotation grace window and the server kill switch.
    previous_token_hash: str | None = None
    previous_token_expires_at: str | None = None
    paused_at: str | None = None


class Project(SQLModel, table=True):
    __tablename__ = "projects"
    id: str = Field(primary_key=True)
    owner_id: str = Field(foreign_key="users.id", index=True)
    worker_id: str = Field(foreign_key="workers.id")
    display_name: str
    path_key: str  # logical key; raw absolute paths never leave the worker
    policy_id: str | None = None


class Conversation(SQLModel, table=True):
    __tablename__ = "conversations"
    id: str = Field(primary_key=True)
    user_id: str = Field(foreign_key="users.id")
    created_at: str
    last_message_at: str | None = None
    retention_policy: str | None = None  # 'default' | 'ephemeral' | 'keep'


class Message(SQLModel, table=True):
    __tablename__ = "messages"
    id: str = Field(primary_key=True)
    conversation_id: str = Field(foreign_key="conversations.id", index=True)
    role: str  # 'user' | 'assistant' | 'system'
    content_ref: str | None = None
    content: str | None = None
    created_at: str
    provider: str | None = None
    meta: str | None = Field(default=None, sa_column_kwargs={"name": "metadata"})


class AssistantTurn(SQLModel, table=True):
    """One ``POST /v1/assistant/turns`` outcome, stored for idempotent replay (§13)."""

    __tablename__ = "assistant_turns"
    __table_args__ = (
        UniqueConstraint("user_id", "client_request_id", name="ux_assistant_turns_idem"),
    )
    id: str = Field(primary_key=True)
    user_id: str = Field(foreign_key="users.id", index=True)
    client_request_id: str
    conversation_id: str = Field(foreign_key="conversations.id")
    body: str  # the AssistantTurn response JSON, returned verbatim on replay
    created_at: str


class Task(SQLModel, table=True):
    __tablename__ = "tasks"
    __table_args__ = (
        UniqueConstraint("owner_id", "idempotency_key", name="ux_tasks_idem"),
    )
    id: str = Field(primary_key=True)
    owner_id: str = Field(foreign_key="users.id", index=True)
    project_id: str | None = Field(default=None, foreign_key="projects.id")
    worker_id: str | None = Field(default=None, foreign_key="workers.id")
    type: str  # 'coding.request' | 'assistant.query'
    instruction: str | None = None
    requested_capabilities: str | None = None  # JSON array
    granted_capabilities: str | None = None  # JSON array
    state: str
    idempotency_key: str
    max_runtime_seconds: int | None = None
    requires_review: int | None = None  # 0/1
    created_at: str
    updated_at: str
    # Atomic per-task event sequence allocator (== seq of the last event).
    next_seq: int = Field(default=0)
    # When the current attempt was claimed; the runtime backstop measures from it.
    claimed_at: str | None = None
    # When the task last returned from awaiting_approval to running (Phase 5): the
    # runtime backstop measures from here so approval wait never counts as runtime.
    resumed_at: str | None = None


class TaskEvent(SQLModel, table=True):
    __tablename__ = "task_events"
    __table_args__ = (
        UniqueConstraint("task_id", "seq", name="ux_task_events_seq"),
    )
    id: str = Field(primary_key=True)
    task_id: str = Field(foreign_key="tasks.id", index=True)
    seq: int
    kind: str
    payload_ref: str | None = None  # JSON inline or blob ref
    created_at: str


class TaskLease(SQLModel, table=True):
    __tablename__ = "task_leases"
    task_id: str = Field(primary_key=True, foreign_key="tasks.id")
    worker_id: str = Field(foreign_key="workers.id")
    lease_expiry: str
    attempt: int = 1
    heartbeat_at: str | None = None


class Approval(SQLModel, table=True):
    __tablename__ = "approvals"
    id: str = Field(primary_key=True)
    task_id: str = Field(foreign_key="tasks.id", index=True)
    action_summary: str
    action_hash: str
    risk_level: str
    expires_at: str
    nonce: str
    decision: str | None = None  # 'approved' | 'rejected' | None
    decided_at: str | None = None
    decided_by: str | None = None  # device_id
    created_at: str | None = None  # Phase 5: orders TaskDetail.last_approval


class ResultIdempotency(SQLModel, table=True):
    """Remembers (task_id, Idempotency-Key) for POST /v1/tasks/{id}/result."""

    __tablename__ = "result_idempotency"
    task_id: str = Field(primary_key=True, foreign_key="tasks.id")
    key: str = Field(primary_key=True)
    recorded_at: str


class Artifact(SQLModel, table=True):
    __tablename__ = "artifacts"
    id: str = Field(primary_key=True)
    task_id: str = Field(foreign_key="tasks.id", index=True)
    kind: str  # 'diff' | 'log' | 'result' | 'audio' | ...
    # Client-facing file name (e.g. patch.diff, unit-tests.log); never a path.
    name: str = Field(default="")
    size: int = Field(default=0)  # bytes
    storage_key: str
    content_hash: str | None = None
    created_at: str


class AudioClip(SQLModel, table=True):
    """A retained voice clip (only when AUDIO_RETENTION_SECONDS > 0); purged by
    the scheduler together with its blob."""

    __tablename__ = "audio_clips"
    id: str = Field(primary_key=True)
    device_id: str = Field(foreign_key="devices.id", index=True)
    storage_key: str
    size: int = Field(default=0)
    created_at: str = Field(index=True)


class Integration(SQLModel, table=True):
    __tablename__ = "integrations"
    id: str = Field(primary_key=True)
    owner_id: str = Field(foreign_key="users.id")
    provider: str
    scope: str | None = None
    token_ref: str | None = None  # encrypted blob ref; never plaintext
    revoked_at: str | None = None


class MemoryItem(SQLModel, table=True):
    __tablename__ = "memory_items"
    id: str = Field(primary_key=True)
    owner_id: str = Field(foreign_key="users.id", index=True)
    scope: str  # 'conversation' | 'working' | 'preference' | 'project'
    content: str | None = None
    source_ref: str | None = None
    confidence: float | None = None
    expires_at: str | None = None


class AuditEvent(SQLModel, table=True):
    __tablename__ = "audit_events"
    id: str = Field(primary_key=True)
    actor_id: str | None = None  # device_id / worker_id / user_id / 'system'
    action: str
    resource_id: str | None = None
    outcome: str | None = None  # 'allow' | 'deny' | 'ok' | 'error'
    recorded_at: str = Field(index=True)
    detail: str | None = None  # JSON, redacted (never secrets)


# ---------------------------------------------------------------------------
# Engine / session
# ---------------------------------------------------------------------------

_engine: Engine | None = None


@event.listens_for(Engine, "connect")
def _set_sqlite_pragma(dbapi_connection, _record):  # noqa: ANN001
    """Enable WAL and sane durability on every SQLite connection.

    Foreign keys are DECLARED in the schema (kept for a mechanical move to
    PostgreSQL) but NOT enforced at the SQLite runtime level. These SQLModel
    models define no ORM relationships, so SQLAlchemy's unit-of-work does not
    order cross-table inserts by FK dependency; runtime enforcement would reject
    valid parent+child inserts committed together. Ownership/validity is enforced
    in the application layer (owner-scoping, explicit existence checks).
    """
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA synchronous=NORMAL")
    # Under the threaded server + a separate worker process, concurrent writers
    # must wait for the write lock rather than fail immediately with SQLITE_BUSY.
    cursor.execute("PRAGMA busy_timeout=5000")
    cursor.close()


def make_engine(settings: Settings) -> Engine:
    db_file: Path = settings.db_file
    db_file.parent.mkdir(parents=True, exist_ok=True)
    return create_engine(
        f"sqlite:///{db_file.as_posix()}",
        connect_args={"check_same_thread": False},
    )


def get_engine() -> Engine:
    global _engine
    if _engine is None:
        _engine = make_engine(get_settings())
    return _engine


def set_engine(engine: Engine | None) -> None:
    """Test seam: swap the process-wide engine."""
    global _engine
    _engine = engine


def _migrate(engine: Engine) -> None:
    """Additive migrations for columns added after a DB was first created.

    ``create_all`` only creates missing tables; existing ``var/assistant.db``
    files need the new ``tasks`` columns added in place.
    """
    with engine.begin() as conn:
        cols = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(tasks)")}
        if "next_seq" not in cols:
            conn.exec_driver_sql(
                "ALTER TABLE tasks ADD COLUMN next_seq INTEGER NOT NULL DEFAULT 0"
            )
            # Seed the allocator from the events already stored.
            conn.exec_driver_sql(
                "UPDATE tasks SET next_seq = (SELECT COALESCE(MAX(seq), 0) "
                "FROM task_events WHERE task_events.task_id = tasks.id)"
            )
        if "claimed_at" not in cols:
            conn.exec_driver_sql("ALTER TABLE tasks ADD COLUMN claimed_at TEXT")
        if "resumed_at" not in cols:
            conn.exec_driver_sql("ALTER TABLE tasks ADD COLUMN resumed_at TEXT")

        # Phase 5: approvals carry a creation time (TaskDetail.last_approval ordering).
        pcols = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(approvals)")}
        if pcols and "created_at" not in pcols:
            conn.exec_driver_sql("ALTER TABLE approvals ADD COLUMN created_at TEXT")

        # Phase 3: artifacts carry a client-facing name and a byte size.
        acols = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(artifacts)")}
        if "name" not in acols:
            conn.exec_driver_sql(
                "ALTER TABLE artifacts ADD COLUMN name TEXT NOT NULL DEFAULT ''"
            )
            conn.exec_driver_sql(
                "UPDATE artifacts SET name = 'result.json' WHERE kind = 'result' AND name = ''"
            )
        if "size" not in acols:
            conn.exec_driver_sql(
                "ALTER TABLE artifacts ADD COLUMN size INTEGER NOT NULL DEFAULT 0"
            )

        # Phase 6: session lifetimes, worker rotation/pause, push registration.
        _add_missing(conn, "device_sessions", {
            "refresh_expires_at": "TEXT", "previous_refresh_hash": "TEXT",
        })
        _add_missing(conn, "workers", {
            "previous_token_hash": "TEXT", "previous_token_expires_at": "TEXT",
            "paused_at": "TEXT",
        })
        _add_missing(conn, "devices", {
            "push_token": "TEXT", "push_platform": "TEXT", "push_environment": "TEXT",
            "push_updated_at": "TEXT",
        })


def _add_missing(conn, table: str, columns: dict[str, str]) -> None:  # noqa: ANN001
    """``ALTER TABLE ADD COLUMN`` for each column the table lacks (nullable only)."""
    existing = {row[1] for row in conn.exec_driver_sql(f"PRAGMA table_info({table})")}
    if not existing:
        return  # table does not exist yet; create_all made it with every column
    for name, decl in columns.items():
        if name not in existing:
            conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")


def init_db(engine: Engine | None = None) -> None:
    engine = engine or get_engine()
    SQLModel.metadata.create_all(engine)
    _migrate(engine)


def get_session() -> Iterator[Session]:
    with Session(get_engine()) as session:
        yield session
