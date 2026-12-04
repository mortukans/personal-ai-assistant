# Backend — Personal AI Assistant orchestration server

FastAPI orchestration backend. **The backend is the policy authority**; mobile
clients and the PC worker are untrusted. Model output is treated as untrusted
instructions until checked against policy. See `../../BUILD_SPEC.md` and
`../../contracts/` (the contract wins over this README).

Runs fully **offline with no API keys**: all AI providers default to deterministic
mocks. SQLite in WAL mode; large blobs (audio/diffs/logs) live under `var/blobs/`.

## Requirements

- Python 3.12+
- Windows / macOS / Linux

## Install

```powershell
cd services/backend
python -m venv .venv; .\.venv\Scripts\Activate.ps1      # Windows
# python3 -m venv .venv && source .venv/bin/activate    # macOS/Linux
pip install -e ".[dev]"
copy .env.example .env                                   # cp on macOS/Linux
```

## Run

```powershell
uvicorn app.main:app --reload --port 8077
```

- Health:   http://localhost:8077/health
- API docs: http://localhost:8077/docs

### First run: pair the first device and the PC (operator CLI)

No route mints a session without pairing. The operator CLI on the backend host
creates (or reuses) the single owner user and prints short-lived pairing codes:

```powershell
python -m app.cli pair-code            # device pairing code -> type it into the iPhone/Watch app
python -m app.cli pair-code --worker   # worker pairing challenge -> python -m worker.pair <challenge>
python -m app.cli list-devices
python -m app.cli revoke-device <device_id>
```

Codes are `xxxx-xxxx-xxxx` lowercase hex (worker challenges are 32 hex chars);
`pair/finish` and `workers/pair/finish` accept them case-insensitively and strip
whitespace. Once one phone is paired it can mint codes for further devices
(`POST /v1/auth/device/pair/start`) and a PC challenge (`POST /v1/workers/pair/start`).

The CLI uses the same `DB_PATH` as the server (from `.env`), so run it from
`services/backend` with the same environment.

### Dev credentials without pairing (opt-in)

`POST /v1/auth/dev/bootstrap` exists only when `ENABLE_DEV_ROUTES=true` (default
**false**: anyone who can reach the port could otherwise mint a worker token).
It is idempotent on `subject="dev"` — one user, one `dev-iphone` device, one
`dev-worker` — and every call mints fresh tokens (the previous device session is
revoked and the worker token rotated):

```powershell
$env:ENABLE_DEV_ROUTES = "true"; uvicorn app.main:app --port 8077
curl -X POST http://localhost:8077/v1/auth/dev/bootstrap
```

Use `access_token` as `Authorization: Bearer <token>` for device/user endpoints,
and `worker_token` for worker endpoints.

### Runtime behaviour worth knowing

- **Only `POST /v1/tasks/{id}/result` finalizes a task.** Worker events of type
  `task.completed` / `task.failed` / `task.canceled` are stored but never change
  state (no false success). An illegal transition is a `409`.
- **Scheduler** (lifespan task, every `LEASE_SECONDS/2`): stale-lease recovery
  (liveness first, destructive guard, then re-queue from `claimed`/`running`/
  `awaiting_approval`), expiry of tasks queued longer than `QUEUED_TTL_SECONDS`,
  and a backstop that marks claimed/running tasks `expired` once they exceed
  `max_runtime_seconds + RUNTIME_GRACE_SECONDS` (event type `task.expired`).
- **SSE** `GET /v1/tasks/{id}/events` with `Accept: text/event-stream` stays open
  and tails new events (`id:` = sequence, `: keepalive` every ~15 s) until the task
  is terminal. Plain JSON is returned otherwise.
- **Long-poll** `GET /v1/workers/next-task?worker_id=…&wait=<s>` (default 20,
  max 25) re-checks about once per second and returns `204` when nothing was
  queued. Claims are atomic; a task bound to a project is claimable only by that
  project's worker.
- `GET /v1/approvals?status=pending|decided|all` lists the caller's approvals
  across tasks (default pending = undecided and unexpired).
- `POST /v1/tasks/{id}/result` honours `Idempotency-Key`: a repeat returns the
  same detail and stores nothing new.

## Test

```powershell
pytest            # or: python -m pytest
ruff check .
```

All tests pass offline with no network and no API keys.

## Layout

```
app/
  main.py          FastAPI app + lifespan (creates SQLite schema, starts the scheduler), /health
  cli.py           Operator CLI: pair-code [--worker], list-devices, revoke-device
  config.py        Settings + SecretStore seam (BACKEND_PORT=8077, DB under var/)
  db.py            Engine (WAL pragma), session dep, SQLModel models (every table)
  ids.py           uuid4 / ISO-8601-Z / token hashing helpers
  security.py      Bearer auth: device-session scope + worker-token scope, owner guard
  logging_config.py  Structured JSON logs (trace_id/task_id/client_request_id) + redaction
  errors.py        RFC-7807-ish error envelope
  schemas.py       Pydantic v2 request/response models (match openapi.yaml)
  routers/         One module per tag; every path in openapi.yaml (+ /v1/auth/dev/*)
  tasks/           state_machine.py (exact states) + service.py (idempotency, events,
                   atomic claim/sequence, leases, recovery with destructive guard)
                   + scheduler.py (periodic tick: recovery, queued TTL, runtime backstop)
  policy/          capability->risk map, grants, scoped approvals (APR-01/APR-02)
  providers/       ChatModel / SpeechToText / TextToSpeech adapters (mock default)
  audit/           append-only audit_events writer (redacted)
  blobs/           filesystem blob store (var/blobs/<kind>/<sha256>)
tests/             pytest suite (AUTH/PAIR/JOB/APR/PRIV ids), offline
```

## Security posture (enforced; see tests)

- Two Bearer scopes: device session vs worker token. Tokens are opaque random
  strings; only SHA-256 hashes are stored.
- Every resource is owner-scoped; cross-user access returns 403/404 with no leak.
- `POST /v1/tasks` is idempotent on `client_request_id` (one task, one queue entry).
- A worker claim creates a **lease**. Stale-lease recovery checks worker liveness
  **before** any re-execution and **never** blindly re-runs a destructive action.
- `git_push` (and anything destructive) needs a **fresh, single-use, time-limited**
  approval — never implied by task submission. Decisions reject stale hashes
  (APR-01) and replayed nonces (APR-02), and deny on expiry.
- Secrets never appear in logs, responses, or the audit trail (redaction + PRIV-02).

## Providers (mock default; real adapters behind interfaces)

| Interface      | Mock (default) | Real adapter (opt-in via config + secret) |
|----------------|----------------|-------------------------------------------|
| `ChatModel`    | deterministic  | Anthropic Messages API, model `claude-opus-5-5` |
| `SpeechToText` | deterministic  | OpenAI `gpt-transcribe`                    |
| `TextToSpeech` | synthetic WAV  | ElevenLabs (default) / OpenAI              |

Select with `CHAT_PROVIDER` / `STT_PROVIDER` / `TTS_PROVIDER` in `.env`. Real
adapters read their key from the `SecretStore` and raise a clear error if selected
without a key — the mock path never needs one.
