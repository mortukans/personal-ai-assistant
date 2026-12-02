-- Canonical data model. SQLite-first (WAL), written so a move to PostgreSQL is mechanical:
--   * UUID PKs stored as TEXT (lowercase uuid4)
--   * timestamps stored as TEXT ISO-8601 UTC ('Z')
--   * no SQLite-only column types; JSON stored as TEXT
-- Large blobs (audio, diffs, logs) live OUTSIDE the DB in var/blobs/<hash>; tables keep refs only.

CREATE TABLE users (
  id            TEXT PRIMARY KEY,
  identity_provider TEXT,                 -- 'apple' | 'local' (MVP)
  subject       TEXT,
  created_at    TEXT NOT NULL
);

CREATE TABLE devices (
  id            TEXT PRIMARY KEY,
  user_id       TEXT NOT NULL REFERENCES users(id),
  type          TEXT NOT NULL,            -- 'iphone' | 'watch'
  name          TEXT,
  public_key    TEXT,                     -- base64 device public key
  last_seen_at  TEXT,
  revoked_at    TEXT
);
CREATE INDEX ix_devices_user ON devices(user_id);

CREATE TABLE device_sessions (
  id              TEXT PRIMARY KEY,
  device_id       TEXT NOT NULL REFERENCES devices(id),
  access_token_hash  TEXT NOT NULL,
  refresh_token_hash TEXT NOT NULL,
  expires_at      TEXT NOT NULL,
  revoked_at      TEXT
);
CREATE INDEX ix_dsessions_device ON device_sessions(device_id);

CREATE TABLE pairing_codes (
  code          TEXT PRIMARY KEY,
  user_id       TEXT NOT NULL REFERENCES users(id),
  kind          TEXT NOT NULL,            -- 'device' | 'worker'
  expires_at    TEXT NOT NULL,
  consumed_at   TEXT
);

CREATE TABLE workers (
  id            TEXT PRIMARY KEY,
  user_id       TEXT NOT NULL REFERENCES users(id),
  name          TEXT,
  platform      TEXT,
  capabilities  TEXT,                     -- JSON array
  token_hash    TEXT,
  last_heartbeat TEXT,
  revoked_at    TEXT
);
CREATE INDEX ix_workers_user ON workers(user_id);

CREATE TABLE projects (
  id            TEXT PRIMARY KEY,
  owner_id      TEXT NOT NULL REFERENCES users(id),
  worker_id     TEXT NOT NULL REFERENCES workers(id),
  display_name  TEXT NOT NULL,
  path_key      TEXT NOT NULL,            -- logical key; the worker maps to a local ABSOLUTE path. Raw paths never leave the worker.
  policy_id     TEXT
);
CREATE INDEX ix_projects_owner ON projects(owner_id);

CREATE TABLE conversations (
  id            TEXT PRIMARY KEY,
  user_id       TEXT NOT NULL REFERENCES users(id),
  created_at    TEXT NOT NULL,
  last_message_at TEXT,
  retention_policy TEXT                   -- 'default' | 'ephemeral' | 'keep'
);

CREATE TABLE messages (
  id            TEXT PRIMARY KEY,
  conversation_id TEXT NOT NULL REFERENCES conversations(id),
  role          TEXT NOT NULL,            -- 'user' | 'assistant' | 'system'
  content_ref   TEXT,                     -- inline text or blob ref
  content       TEXT,
  created_at    TEXT NOT NULL,
  provider      TEXT,
  metadata      TEXT                      -- JSON
);
CREATE INDEX ix_messages_conv ON messages(conversation_id);

CREATE TABLE tasks (
  id            TEXT PRIMARY KEY,
  owner_id      TEXT NOT NULL REFERENCES users(id),
  project_id    TEXT REFERENCES projects(id),
  worker_id     TEXT REFERENCES workers(id),
  type          TEXT NOT NULL,            -- 'coding.request' | 'assistant.query'
  instruction   TEXT,
  requested_capabilities TEXT,            -- JSON array
  granted_capabilities   TEXT,            -- JSON array (policy decision)
  state         TEXT NOT NULL,            -- see BUILD_SPEC task states
  idempotency_key TEXT NOT NULL,          -- client_request_id
  max_runtime_seconds INTEGER,
  requires_review INTEGER,                -- 0/1
  created_at    TEXT NOT NULL,
  updated_at    TEXT NOT NULL
);
CREATE UNIQUE INDEX ux_tasks_idem ON tasks(owner_id, idempotency_key);
CREATE INDEX ix_tasks_owner_state ON tasks(owner_id, state);

CREATE TABLE task_events (
  id            TEXT PRIMARY KEY,
  task_id       TEXT NOT NULL REFERENCES tasks(id),
  seq           INTEGER NOT NULL,         -- monotonic per task
  kind          TEXT NOT NULL,
  payload_ref   TEXT,                     -- JSON inline or blob ref
  created_at    TEXT NOT NULL
);
CREATE UNIQUE INDEX ux_task_events_seq ON task_events(task_id, seq);

CREATE TABLE task_leases (
  task_id       TEXT PRIMARY KEY REFERENCES tasks(id),
  worker_id     TEXT NOT NULL REFERENCES workers(id),
  lease_expiry  TEXT NOT NULL,
  attempt       INTEGER NOT NULL DEFAULT 1,
  heartbeat_at  TEXT
);

CREATE TABLE approvals (
  id            TEXT PRIMARY KEY,
  task_id       TEXT NOT NULL REFERENCES tasks(id),
  action_summary TEXT NOT NULL,
  action_hash   TEXT NOT NULL,
  risk_level    TEXT NOT NULL,
  expires_at    TEXT NOT NULL,
  nonce         TEXT NOT NULL,
  decision      TEXT,                     -- 'approved' | 'rejected' | NULL
  decided_at    TEXT,
  decided_by    TEXT                      -- device_id
);
CREATE INDEX ix_approvals_task ON approvals(task_id);

CREATE TABLE artifacts (
  id            TEXT PRIMARY KEY,
  task_id       TEXT NOT NULL REFERENCES tasks(id),
  kind          TEXT NOT NULL,            -- 'diff' | 'log' | 'audio' | ...
  storage_key   TEXT NOT NULL,            -- path under var/blobs
  content_hash  TEXT,
  created_at    TEXT NOT NULL
);

CREATE TABLE integrations (
  id            TEXT PRIMARY KEY,
  owner_id      TEXT NOT NULL REFERENCES users(id),
  provider      TEXT NOT NULL,
  scope         TEXT,
  token_ref     TEXT,                     -- encrypted blob ref; never plaintext
  revoked_at    TEXT
);

CREATE TABLE memory_items (
  id            TEXT PRIMARY KEY,
  owner_id      TEXT NOT NULL REFERENCES users(id),
  scope         TEXT NOT NULL,            -- 'conversation' | 'working' | 'preference' | 'project'
  content       TEXT,
  source_ref    TEXT,
  confidence    REAL,
  expires_at    TEXT
);
CREATE INDEX ix_memory_owner_scope ON memory_items(owner_id, scope);

CREATE TABLE audit_events (
  id            TEXT PRIMARY KEY,
  actor_id      TEXT,                     -- device_id / worker_id / user_id / 'system'
  action        TEXT NOT NULL,
  resource_id   TEXT,
  outcome       TEXT,                     -- 'allow' | 'deny' | 'ok' | 'error'
  recorded_at   TEXT NOT NULL,
  detail        TEXT                      -- JSON, redacted (never secrets)
);
CREATE INDEX ix_audit_recorded ON audit_events(recorded_at);
