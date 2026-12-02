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

### Seed dev credentials (no pairing hardware)

`POST /v1/auth/dev/bootstrap` (dev-only, gated by `ENABLE_DEV_ROUTES=true`)
creates a user + paired iPhone device + session + paired worker and returns the
plaintext access/refresh/worker tokens:

```powershell
curl -X POST http://localhost:8077/v1/auth/dev/bootstrap
```

Use `access_token` as `Authorization: Bearer <token>` for device/user endpoints,
and `worker_token` for worker endpoints. The real pairing endpoints
(`/v1/auth/device/pair/*`, `/v1/workers/pair/*`) are implemented per the spec.

## Test

```powershell
pytest            # or: python -m pytest
ruff check .
```

All tests pass offline with no network and no API keys.

## Layout

```
app/
  main.py          FastAPI app + lifespan (creates SQLite schema), /health
  config.py        Settings + SecretStore seam (BACKEND_PORT=8077, DB under var/)
  db.py            Engine (WAL pragma), session dep, SQLModel models (every table)
  ids.py           uuid4 / ISO-8601-Z / token hashing helpers
  security.py      Bearer auth: device-session scope + worker-token scope, owner guard
  logging_config.py  Structured JSON logs (trace_id/task_id/client_request_id) + redaction
  errors.py        RFC-7807-ish error envelope
  schemas.py       Pydantic v2 request/response models (match openapi.yaml)
  routers/         One module per tag; every path in openapi.yaml (+ /v1/auth/dev/*)
  tasks/           state_machine.py (exact states) + service.py (idempotency, events,
                   leases, stale-lease recovery with destructive guard)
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
