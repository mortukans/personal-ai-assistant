# Architecture

Status: blueprint-stage. The authoritative cross-component contract is [`BUILD_SPEC.md`](../BUILD_SPEC.md) plus [`contracts/`](../contracts/); this document explains the shape and trust boundaries and does not override them. Data model: [`DATA_MODEL.sql`](DATA_MODEL.sql).

## System overview

```
 +--------------+      +--------------+
 | Apple Watch  |      |   iPhone     |        UNTRUSTED CLIENTS
 | (independent |      |  (manage,    |        device-bound tokens
 |  watchOS app)|      |   approve)   |
 +------+-------+      +------+-------+
        |   HTTPS /v1 (device session token)
        +----------+----------+
                   v
 ============ TRUST BOUNDARY 1 (internet / TLS / auth) ============
 +-------------------------------------------------------------+
 |  BACKEND  (FastAPI, SQLite WAL + var/blobs)                 |
 |  identity & pairing - policy authority - task state machine |
 |  approvals - idempotency - leases - event log (seq)         |
 |  voice adapters (STT/TTS) - LLM calls - secret store        |
 +----------------------------^--------------------------------+
                              |  outbound-only HTTPS from worker
                              |  (worker token, long-poll, lease)
 ============ TRUST BOUNDARY 2 (home PC edge) ====================
 +-------------------------------------------------------------+
 |  PC WORKER  (on the user's PC, listens on nothing)          |
 |  project_id -> local path map - git worktree ai/task-<uuid> |
 |  executable allowlist - test runner - evidence capture      |
 |        |                                                    |
 |        v  Claude Agent SDK / mock adapter (CodingAgent)     |
 |  ===== TRUST BOUNDARY 3: model output = untrusted ====      |
 +-------------------------------------------------------------+
```

## Components

| Component | Role | Trust |
|---|---|---|
| `apps/apple` (iPhone + Watch + `AssistantKit`) | Voice capture, task submission, approvals, status | Untrusted. Never supplies filesystem paths, holds no provider keys. |
| `services/backend` | Policy authority: identity, tasks, approvals, events, voice/LLM adapters | Trusted core, internet-facing. |
| `services/pc-worker` | Executes coding tasks in a worktree, captures evidence | High-risk execution environment; outbound-only. |
| Model (Claude) | Proposes actions as text/tool calls | Untrusted. Can request, cannot authorize. |

## Trust boundaries

1. **Client to backend.** Every call is authenticated (device token or worker token, distinct scopes). Lists are owner-scoped; cross-user access returns 403 with no metadata leak.
2. **Backend to worker.** One direction only: the worker dials out. The backend can never push into the PC. A task reaches the PC only as a lease-claimed job the worker chose to fetch.
3. **Worker to model.** Model output and repo content are untrusted instructions. The worker, not the model, owns git, the worktree, test execution and verification; the model's self-report is never the result.

## Key mechanisms (see BUILD_SPEC sections 4 and 7)

- **No false success:** `completed` only after machine-verified evidence (exit codes, real `git diff`, test output) is persisted.
- **Idempotency:** `POST /v1/tasks` requires `client_request_id`; replay returns the same task.
- **Leases:** `next-task` creates a lease; expiry makes a task recoverable only after the old process is established not to be running.
- **Events:** per-task monotonic `sequence`; clients resume with `?after=<seq>`. APNs is only a refetch hint, never a transport.
- **Approvals:** `git_push`/commit/deploy need a separate fresh approval (id, `action_hash`, nonce, `expires_at`); expiry means deny.

## Voice path

Record short clip on device, upload, STT provider, text to Claude, text to TTS provider, play. Claude is text-to-text only; providers sit behind `SpeechToText`/`TextToSpeech` adapters, keys server-side.

## Deployment variants

Details and cautions in [`infra/deployment/README.md`](../infra/deployment/README.md).

| Variant | Backend | Worker | Exposure | Use |
|---|---|---|---|---|
| A. Home-hosted | Home | Home | Home network on internet | Avoid for pilot |
| B. Small hosted backend + home PC worker | VPS/container | Home PC, outbound | One HTTPS endpoint | **Recommended for robust pilot** |
| C. Tailscale-only | Home, tailnet | Home PC, tailnet | None public | Single-user; Watch reachability unverified |

## Storage

SQLite (WAL) now, written for a mechanical move to PostgreSQL ([ADR 0001](adr/0001-sqlite-first.md)). Large blobs live in `var/blobs/`, referenced from the DB.

## Honest status

Backend and worker are real Python code with tests; Apple apps are SwiftUI source built on a Mac; far-edge integrations are stubs. Nothing here claims production use. Track progress in `docs/STATUS.md`.
