# ADR 0001: SQLite first, PostgreSQL-ready schema

- Status: Accepted
- Date: 2026-12-02

## Context

The backend is a single-user (initially) orchestration server with modest write volume. We want zero-ops local development, easy backups, and a runnable prototype on a Windows dev machine. We also expect to need a networked database if the system becomes multi-user or runs multiple backend instances.

## Decision

Use **SQLite in WAL mode** via SQLModel/SQLAlchemy for the prototype. Write the schema (`docs/DATA_MODEL.sql`) so a later move to PostgreSQL is mechanical: UUID primary keys as lowercase TEXT, timestamps as ISO-8601 UTC TEXT, JSON stored as TEXT, no SQLite-only column types. Store large blobs (audio, diffs, logs) outside the DB in `var/blobs/`, keeping only references.

## Consequences

- Positive: no database server to run; tests and dev are fast; backup is a file operation ([`infra/backup`](../../infra/backup/README.md)).
- Positive: constraints we rely on (unique `(owner_id, idempotency_key)`, unique `(task_id, seq)`) are portable.
- Negative: a single writer; one backend process only. No horizontal scaling.
- Negative: backups must be WAL-aware; DB and blob store must be backed up together.
- Negative: "mechanical" is a goal, not proven: a Postgres migration still needs a driver/URL switch, native types where useful, and a data migration, and has not been rehearsed. `infra/docker-compose.dev.yml` carries only a commented Postgres stub.
- Revisit when: multiple backend instances, multi-tenant use, or write contention appears.
