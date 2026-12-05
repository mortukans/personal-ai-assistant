# BUILD_SPEC — Authoritative cross-component contract

Every component (backend, PC worker, iOS, watchOS) MUST conform to this file. When in doubt, this file and `contracts/` win over prose in any component README.

## 0. Principles (from the v1.1 review)

- The **backend is the policy authority**. Clients (iPhone/Watch) are untrusted. The worker is a separate high-risk execution environment. **Model output is untrusted instructions** until checked against policy.
- **An LLM can request an action but cannot authorize its own action.** Every side-effecting action is gated by policy + (for high risk) explicit human approval.
- **No false success.** "Completed" is only reported after the worker returns machine-verified evidence (exit codes, diffs, test output) and the server persists it.
- **Idempotency everywhere.** A network timeout must never cause a duplicate destructive execution.
- **No secrets in clients, logs, prompts, or git.** API keys live in the backend secret store; device/worker credentials in OS keychains.

## 1. Transport & versioning

- Base URL: `/v1`. JSON over HTTPS. Dev: `http://localhost:8077`.
- Auth: `Authorization: Bearer <token>`.
  - **Device session token** — issued to a paired iPhone/Watch after pairing. Device-bound, short-lived access token + rotating refresh token.
  - **Worker token** — issued to a paired PC worker; distinct scope (`worker:*`). Worker makes only **outbound** calls.
- All list endpoints are owner-scoped: a caller only ever sees its own user's resources. Cross-user access → `403`, no metadata leak.
- Errors: RFC-7807-ish JSON `{ "error": { "code": "...", "message": "...", "request_id": "..." } }` with proper HTTP status (`401` unauth, `403` forbidden, `404` not found, `409` conflict/idempotency, `422` validation, `429` rate-limit).

## 2. Canonical enums (use these exact string values everywhere)

### Task state machine
`created → validated → queued → claimed → running → awaiting_approval → running → completed | failed | canceled | expired`

States: `created`, `validated`, `queued`, `claimed`, `running`, `awaiting_approval`, `completed`, `failed`, `canceled`, `expired`.

### Task types
`coding.request`, `assistant.query`.

### Capabilities (requested per task; granted by policy)
`read_repo`, `edit_branch`, `run_tests`, `run_build`, `format_code`, `git_commit`, `git_push`, `network_access`.

### Risk classes (ascending)
`read_only`, `workspace_edit`, `local_test`, `network_access`, `git_write`, `external_send`, `destructive`.

Mapping capability → risk: `read_repo`→read_only; `edit_branch`/`format_code`→workspace_edit; `run_tests`/`run_build`→local_test; `network_access`→network_access; `git_commit`→git_write; `git_push`→git_write (requires fresh approval); anything deleting outside worktree→destructive.

### Event types (dot-namespaced)
`task.created`, `task.validated`, `task.queued`, `task.claimed`, `task.started`, `task.progress`, `task.analyzing`, `task.modifying`, `task.test_run.completed`, `task.awaiting_approval`, `task.approval.decided`, `task.diff.ready`, `task.completed`, `task.failed`, `task.canceled`, `task.expired` (scheduler-emitted; payload `reason: queued_ttl | max_runtime`).

### Approval decisions
`approved`, `rejected`. Approvals carry a stable `id`, `action_hash`, `risk_level`, `expires_at`, `nonce`, and safe default = **deny on expiry**.

## 3. REST API (see `contracts/openapi.yaml` for full schemas)

```
GET    /health                               -> {status, version, time}
GET    /v1/me                                -> current user + device
POST   /v1/auth/device/pair/start            -> {pairing_code, expires_at}        (called by iPhone, owner-authenticated path)
POST   /v1/auth/device/pair/finish           -> {device_id, access_token, refresh_token}
POST   /v1/auth/token/refresh                 -> {access_token, refresh_token}
GET    /v1/devices                           -> [device]
DELETE /v1/devices/{device_id}               -> revoke device

GET    /v1/workers                           -> [worker]
POST   /v1/workers/pair/start                -> {pairing_challenge, expires_at}
POST   /v1/workers/pair/finish               -> {worker_id, worker_token}
POST   /v1/workers/{worker_id}/heartbeat     -> {ok}                              (worker token)
GET    /v1/workers/next-task?worker_id=...   -> claimed task or 204               (worker token, long-poll; lease)
POST   /v1/tasks/{id}/events                 -> append worker event               (worker token)
POST   /v1/tasks/{id}/result                 -> submit coding task output         (worker token)

GET    /v1/projects                          -> [project]
POST   /v1/projects                          -> create project (path_key stays local to worker)

POST   /v1/conversations                     -> {id}
POST   /v1/conversations/{id}/messages       -> {message}
GET    /v1/conversations/{id}/messages       -> [message]
POST   /v1/audio/transcriptions              -> {transcript, locale, confidence}  (multipart audio)
POST   /v1/audio/speech                      -> audio bytes (or {audio_url})

GET    /v1/tasks?status=...                  -> [task]
POST   /v1/tasks                             -> create task (requires client_request_id idempotency)
GET    /v1/tasks/{id}                        -> task detail + latest snapshot
GET    /v1/tasks/{id}/events?after=<seq>     -> events after cursor (SSE at Accept: text/event-stream)
POST   /v1/tasks/{id}/cancel                 -> request cancellation
POST   /v1/approvals/{id}/decision           -> {decision, nonce}

POST   /v1/integrations/{provider}/connect   -> OAuth start (phase 3 stubs)
DELETE /v1/integrations/{provider}/{conn_id} -> revoke
```

## 4. Idempotency, leases, events

- `POST /v1/tasks` requires `client_request_id` (UUID). Same id twice → the **same** logical task (return existing, `200`), exactly one queue entry.
- The worker claims via `GET /v1/workers/next-task`, which creates a **lease** (`task_leases`: task_id, worker_id, lease_expiry, attempt). Worker heartbeats extend the lease. On lease expiry with no heartbeat, the backend marks the task recoverable — **but must first establish the old process is not still running** before any re-execution; destructive side effects are never blindly retried.
- Events have a **monotonic server-side `sequence`** per task. Clients reconnect with `?after=<seq>`; no events lost, no duplicates. The event envelope is `contracts/events/event-envelope.schema.json`.

## 5. Data model

Canonical tables in `docs/DATA_MODEL.sql`. Backend uses **SQLite (WAL) via SQLModel/SQLAlchemy** for the prototype; schema is written so a later move to PostgreSQL is mechanical (UUID PKs as text, timestamps as ISO-8601 UTC, no SQLite-only types). Large blobs (audio, diffs, logs) are stored **outside** the DB (filesystem blob store under `var/blobs/`) with DB metadata references.

## 6. Worker ↔ Claude (Tier 2: Claude Agent SDK)

- Default adapter at dev time is **`mock`** (deterministic success/failure/timeout) so the whole loop is provable with no credentials.
- Real adapter is **`claude_agent_sdk`** — the `claude-agent-sdk` Python package (Claude Code as a library: built-in Read/Write/Edit/Bash/Grep tools). Pin and verify the exact package version at implementation time. Default model string: `claude-opus-5-5`. API key from the OS credential store / `ANTHROPIC_API_KEY` env — **never committed, never put in a task prompt**.
- Adapter interface (`CodingAgent`):
  ```python
  class CodingAgent(Protocol):
      async def run(self, job: CodingJob, policy: ProjectPolicy,
                    emit: Callable[[WorkerEvent], Awaitable[None]]) -> CodingResult: ...
      async def cancel(self) -> None: ...
  ```
- The worker — not the model — owns git, the worktree, test execution, and result verification. The model's self-report is never trusted as the result; the worker captures real `git diff`, changed-files, and test exit codes.
- Selection by env `CLAUDE_ADAPTER=mock|claude_agent_sdk`.

## 7. Security invariants (enforced, with tests)

- Project `project_id → absolute path` lives **only on the worker**. Mobile never supplies a filesystem path. Reject path traversal, symlink escapes, paths outside allowlisted roots.
- Coding runs on a fresh isolated branch/worktree: `ai/task-<uuid>`.
- `git_push` / commit / deploy require a **separate, fresh** approval — never implied by task submission.
- Worker runs an **allowlist** of executables with validated args; never `shell=True` with raw model/user text.
- Secrets & production config excluded from model-readable context by default.
- Repo content (README, issues, source) is treated as **untrusted / possible prompt injection**; it never elevates tool scope.

## 8. Tech + conventions

- **Backend**: Python 3.12+, FastAPI, Pydantic v2, SQLModel, SQLite (WAL), `httpx`, `pytest`, `ruff`, structured JSON logging with `trace_id`/`task_id`/`client_request_id`. Secrets via a `SecretStore` abstraction (env/file for dev; OS store seam).
- **Worker**: Python 3.12+, `httpx` (outbound polling), `claude-agent-sdk` (optional import, lazy), git via subprocess allowlist, `pytest`.
- **Apple**: Swift 6 / SwiftUI, one Xcode project, iOS target + watchOS target + shared `AssistantKit` Swift package (Codable models matching `contracts/`, typed API client, Keychain). Deployment targets confirmed against the research facts sheet (watch SE 2nd-gen 2022).
- IDs: UUIDv4 as lowercase strings. Timestamps: ISO-8601 UTC with `Z`.
- Every component ships a README with run/test commands. Every feature ships tests that assert the §7 invariants where relevant.

## 10. Phase 1+2 decisions (2026-12-04) — these override anything above that conflicts

**First run and pairing**
- The first session is minted by an operator CLI on the backend host: `python -m app.cli pair-code` creates (or reuses) the single owner user and prints a lowercase device pairing code; `--worker` prints a worker pairing challenge. No unauthenticated token-minting route is on by default: `ENABLE_DEV_ROUTES` defaults to **false**, and when enabled the dev bootstrap is idempotent on `subject="dev"` (one user, one worker, one device; fresh tokens each call).
- Pairing codes are case-insensitive: generated lowercase, and `pair/finish` strips + lowercases. Codes are `xxxx-xxxx-xxxx` hex.
- A paired phone can mint codes for further devices (`POST /v1/auth/device/pair/start`, owner-authenticated) and a PC challenge (`POST /v1/workers/pair/start`). The worker completes pairing with `python -m worker.pair <challenge>`.
- Clients must let the user set the backend base URL **before** pairing, validate it (scheme + host), and rebuild their session when it changes. The supported remote path is HTTPS via Tailscale (`tailscale serve` / `tailscale cert`); no ATS exceptions ship in the apps.

**Truthful state**
- Only `POST /v1/tasks/{id}/result` finalizes a task. Worker events of type `task.completed` / `task.failed` / `task.canceled` are stored but never change `state`.
- Allowed transitions add `running → queued` and `awaiting_approval → queued` (recovery) and `claimed → awaiting_approval`. An illegal transition is a `409`, never a 500.
- The server runs a scheduler (lifespan task, every `lease_seconds/2`): stale-lease recovery (liveness first, destructive guard, then re-queue), expiry of `queued` tasks older than `QUEUED_TTL_SECONDS`, and a server-side backstop that marks tasks `expired` once they exceed `max_runtime_seconds` plus a grace period.
- A claim is atomic (`UPDATE … WHERE state='queued'`, one winner). A task bound to a project is claimable only by that project's worker. `project_id`/`worker_id` on create must belong to the caller.
- Event sequence numbers are allocated atomically; a collision never rolls back the state change recorded in the same request.
- `ClaimedTask` carries `max_runtime_seconds` and `requires_review`; the worker enforces the cap and reports `review_required` from it.
- `GET /v1/workers/next-task?wait=<s>` is a real long-poll (default 20 s, max 25 s). Idle workers do not spin.
- `POST /v1/tasks/{id}/result` honours `Idempotency-Key`: a repeat returns the same detail and stores nothing new.
- The worker treats `canceled`, `expired` **and `failed`** as stop states, honours its kill switch mid-run, and cancels the job after 3 consecutive heartbeat failures. Workspace preparation failures are submitted as `failed`; branches are per attempt (`ai/task-<id>-a<attempt>`).

**Live updates**
- SSE on `GET /v1/tasks/{id}/events` stays open and tails new events (`id:` = sequence, heartbeat comment every ~15 s) until a terminal state. Clients still poll task detail as a fallback and refresh lists while visible.
- `GET /v1/approvals?status=pending` lists the caller's pending, unexpired approvals across tasks; clients use it rather than opening every task.

## 11. Phase 3 decisions (2026-12-04) — real coding tasks from the phone, with diffs

**Artifacts (the evidence reaches the phone)**
- `POST /v1/tasks/{id}/artifacts?kind=diff|log&name=…` (worker token, raw body, 5 MB cap, content-addressed in the blob store, `Artifact` row) → `ArtifactMeta`. `GET /v1/tasks/{id}/artifacts` lists metadata and `GET /v1/tasks/{id}/artifacts/{artifact_id}` returns the bytes; both owner-scoped. `TaskDetail.artifacts` carries the same metadata. Audio clips stay as they are.
- The worker uploads, **before** `POST …/result`: the real patch (`kind=diff`, `name=patch.diff`, from `git diff` against `base_head` including untracked files) whenever anything changed, and each allowlisted command's captured output (`kind=log`, `name=<command_id>.log`). `CodingResult.artifacts` lists the returned ids (diff first). `task.diff.ready` payload is `{artifact_id, files}`. The fake `diff-ref:` placeholder is gone; clients identify the diff by `ArtifactMeta.kind`.
- Uploads are retried; if an artifact still cannot be uploaded the result is submitted without it and `error` notes it (never a fabricated id).

**Edit retention (capability-faithful)**
- With `edit_branch` only, the edits are preserved as the uploaded patch (re-applyable with `git apply`); the per-attempt branch is deleted after upload and `commit_created` is `false`.
- With `git_commit` granted, the worker commits the edits on the per-attempt branch as `Assistant Worker <worker@local>` with the task id in the message, keeps the branch, and reports `commit_created: true`. The commit never leaves the machine; `git_push` is still Phase 5. (Whether `git_commit` itself needs a fresh approval is decided with the approval loop in Phase 5; until then the backend grants it like any capability.)

**Result delivery**
- If `POST …/result` fails after the client's retries, the worker spools the result JSON locally (`var/spool/<task_id>-a<attempt>.json`) and re-submits it with the same `Idempotency-Key` at the start of later loop iterations; the worktree is cleaned up only after a 2xx or a spool write.

**iOS**
- A "New task" composer: instruction, project picker (`GET /v1/projects`; the worker is the project's), capability toggles (default `read_repo`, `edit_branch`, `run_tests`), runtime cap, `requires_review` → `POST /v1/tasks` with a fresh `client_request_id`. Entry points on Tasks and Home. "Add project" on Projects: display name, worker picker (`GET /v1/workers`), `path_key` → `POST /v1/projects`, with copy explaining the worker maps `path_key` locally in `WORKER_PROJECTS`.
- Retry re-submits with the original `project_id`, `worker_id`, capabilities and runtime cap.
- Diff review fetches the `kind == diff` artifact and renders it (monospaced, +/- tinted, file headers), with each log artifact viewable; the file-level summary stays. No artifact → the screen says so instead of hiding the button.

## 12. Phase 4 decisions (2026-12-04) — real Claude, safely

The real adapter uses the **Claude Agent SDK** (`claude-agent-sdk`, pinned `>=0.2.189,<0.3`) — Claude Code as a library. These rules are binding; the mock adapter is unaffected.

**What Claude may touch**
- The SDK is started with `cwd` = the task's worktree, `setting_sources=[]` (no CLAUDE.md, settings or MCP servers from the repo or the user), `system_prompt={"type":"preset","preset":"claude_code","append": <task framing>}`, `permission_mode="default"`, and an explicit `tools=[...]` list: `Read, Glob, Grep` always; `Edit, Write, MultiEdit, NotebookEdit` only with `edit_branch`/`format_code`; `Bash` only when the project has allowlisted commands and `run_tests`/`run_build` is granted; `WebFetch`/`WebSearch` only with `network_access`.
- `allowed_tools` (which PRE-APPROVES, never restricts) is used only for scoped rules derived from the project's allowlisted commands (e.g. `Bash(python -m pytest *)`). Nothing is pre-approved by bare tool name.
- `disallowed_tools` always includes `Bash(git push*)`, `Bash(git commit*)`, `Bash(git remote*)`, `Bash(curl *)`, `Bash(wget *)`, `Bash(Invoke-WebRequest *)`, `Bash(ssh *)`, `Bash(scp *)`, `Bash(rm -rf *)`, and reads/edits of secret paths (`.env`, `.env.*`, `secrets/**`, `*.pem`, `*.key`, `*.p12`, `*.p8`).
- A `PreToolUse` hook is the authority: it **denies** any `Bash` command whose argv prefix is not one of the project's allowlisted commands; any `Read/Edit/Write/Glob/Grep/MultiEdit/NotebookEdit` whose `file_path`/`path` does not resolve inside the worktree (symlinks resolved) or that matches the secret globs; and any tool not in the explicit list. Deny reasons are logged (no content) and surfaced in `task.progress`.
- Worktrees live under the worker's own `var/worktrees/` (configurable via `WORKER_WORKTREE_DIR`), so the confinement root is a path the worker owns, not `%TEMP%`. On Windows, when that path is too deep for Git for Windows (MAX_PATH: `'$GIT_DIR' too big`), the default falls back to `%LOCALAPPDATA%\assistant-worker\worktrees`, still worker-owned. Worktree directory names are short (`<task8>-a<n>-<rand6>`); the full task id is on the branch name.

**What Claude may see**
- Before spawning the SDK, the worker scrubs every secret-hinted variable from its own `os.environ` (`*TOKEN*`, `*SECRET*`, `*PASSWORD*`, `*PASSWD*`, `*API_KEY*`, `*APIKEY*`, `*CREDENTIAL*`, `*PRIVATE_KEY*`, `AWS_*`, `GH_*`, `GITHUB_*`, `ANTHROPIC*`) after loading its settings into memory. Only `ANTHROPIC_API_KEY` is handed back, via `ClaudeAgentOptions(env={...})`. The key is read from `.env`/env (dev) or the OS credential store (later); it is never written to a prompt, log or event.
- The task prompt contains the instruction, the branch name and the allowlisted command ids — never tokens, never the project map.

**Truthful results and spend**
- The `ResultMessage` is captured: `is_error` or `subtype != "success"` → the task is `failed` with `error = subtype` (an interrupt ends as `error_during_execution`, which is reported as `canceled` when the worker requested it). No test is run and no `completed` is reported for an errored run.
- `max_turns` (`WORKER_CLAUDE_MAX_TURNS`, default 40) and `max_budget_usd` (`WORKER_CLAUDE_MAX_BUDGET_USD`, default 2.0) are always set; the runtime cap still applies.
- Cancel/timeout: `interrupt()` is sent while the client is alive, then `disconnect()`; any CLI process tree that survives is killed (best effort, Windows `taskkill /T /F` on the transport's pid when discoverable). The worker-run command runner already kills its own child tree on cancellation.
- Every tool use the model makes is reported as a `task.progress` event (`{tool, path?, denied?}`, throttled), so the phone shows activity during long runs.

**Evidence over intent**
- After the run the worker snapshots `HEAD` and `refs/remotes/*` and compares them with the pre-run snapshot. A commit without `git_commit` granted, or any moved remote ref, makes the task `failed` with the reason — regardless of what the model said. `commit_created`/`pushed` are derived from these snapshots only.
- `run_tests`/`run_build` capabilities are enforced in `Workspace.run_command`; allowlisted executables are resolved to absolute paths at startup (`python` → the worker's interpreter via `python_argv()`), and a command that cannot be resolved makes the worker refuse to start.
- The patch excludes tool caches (`.pytest_cache/`, `__pycache__/`, `*.pyc`, `.mypy_cache/`, `.ruff_cache/`, `node_modules/`, `.DS_Store`), configurable.

**Operator**
- Enabling: `pip install -e ".[claude]"` in `services/pc-worker`, then `CLAUDE_ADAPTER=claude_agent_sdk` and `ANTHROPIC_API_KEY=...` in `.env`. A claude.ai subscription login is not a permitted way to run the SDK — API key only. PyPI wheels bundle the Claude Code binary (source installs, e.g. ARM64 Windows, need the CLI on PATH or `cli_path`).

## 13. Phase 5 decisions (2026-12-04) — approvals, voice and chat

**Intent step (server-side, never creates a task)**
- `POST /v1/assistant/turns` (device auth). Body `AssistantTurnRequest`: `{client_request_id, text, conversation_id?, locale?, source: "watch"|"phone"}`. Response `AssistantTurn`: `{turn_id, conversation_id, answer_text: string|null, proposed_task: ProposedTask|null, provider, model}` where `ProposedTask = {task_type: "coding.request", project_id, project_name, instruction, requested_capabilities: [Capability], max_runtime_seconds: 1800, requires_review: true, reason}`. Exactly one of `answer_text` / `proposed_task` is non-null.
- The server stores the user text and (for answers) the assistant reply as messages in `conversation_id` (created when absent). Idempotent on `(owner, client_request_id)`: a repeat returns the stored turn.
- The intent decision is made by the chat provider from a structured prompt listing the owner's projects (`name`, `id`) and asking for JSON `{"kind": "answer"|"task", "answer": string, "task": {"project": string, "instruction": string, "capabilities": [..]}}`; a task is proposed only when the text names a project the owner has (name match, case-insensitive) and asks for work on it. Unparseable provider output → `answer_text` with the raw text, never a task. The mock provider is deterministic: text containing a project name plus a work verb (`run tests|test|fix|implement|add|change|refactor|update|build`) → proposed task with capabilities `[read_repo, edit_branch, run_tests]` (`fix|implement|add|change|refactor|update` add `edit_branch`; `run tests|test|build` add `run_tests`/`run_build`); otherwise `answer_text = "[mock] <text>"` as today.
- **The human confirms before any task exists.** Clients create the task themselves with `POST /v1/tasks` from `proposed_task` (own `client_request_id`). Nothing in `/v1/assistant/turns` enqueues.
- `POST /v1/tasks` with `task_type=assistant.query` is answered inline by the chat provider: the task is created and immediately finalized `completed` with `result = {status: "completed", summary: <answer>, files_changed: [], test_results: [], review_required: false, artifacts: []}` and a `task.answered` event; it is never queued. `queued_candidates` additionally filters `type == "coding.request"` (defence in depth). Kept for compatibility; the watch and phone use `/v1/assistant/turns`.
- `GET /v1/conversations` lists the owner's conversations newest-first `{id, created_at, last_message_at}`.
- Anthropic chat adapter: `system` is omitted (not `None`) when there is no system message; `max_tokens` comes from `CHAT_MAX_TOKENS` (default 1024); `post_message` builds the turns from the stored history only (the flushed user message is already in it — no duplicated turn).

**Approval loop (git_push)**
- The worker asks for approval only when all hold: `git_push` granted, a remote named `origin` exists in the repo, and the attempt holds a worker-identity commit on the per-attempt branch (so `git_commit` must also be granted; without a commit there is nothing to push and no approval is requested — a note is added to `error`).
- After retaining edits and uploading artifacts, the worker POSTs `task.awaiting_approval` with payload `{capability: "git_push", action_summary: "git push origin <branch>", risk_level: "git_write", branch, commit: <sha>}`. The backend creates the Approval from `action_summary` (hash = sha256 of `"<task_id>|<action_summary>"`, as today) and moves the task to `awaiting_approval`.
- `TaskDetail.last_approval` (new, both decided and undecided; the most recently created approval of the task) is added next to `pending_approval`. The worker polls `GET /v1/tasks/{id}` every 2 s. It pushes only when `last_approval.decision == "approved"`, `last_approval.action_hash` equals the worker's own sha256 of `"<task_id>|<action_summary>"`, and `decided_at` is set. Push = `git push origin HEAD:refs/heads/<branch>` run by the worker (git allowlist gains `push` with exactly that shape; Claude's disallow list is unchanged). `pushed` stays evidence-only: `refs/remotes/origin/<branch>` must have moved.
- Rejection: the backend records the decision and returns the task to `running` (event `task.approval.decided {decision: rejected}`), **not** `failed`: the commit is still valid work. The worker sees `decision == "rejected"`, skips the push and finalizes `completed` with `pushed: false` and the note `"push rejected by user"`. Expiry: the worker waits until `expires_at` (+5 s grace); on expiry it skips the push and finalizes `completed` with the note `"push approval expired"`. The task states `failed`/`canceled`/`expired` seen while waiting stop the worker immediately (no push, result dropped as today).
- Time spent in `awaiting_approval` does not count against `max_runtime_seconds`: the backend's overrun backstop skips tasks in that state (the approval TTL bounds the wait), and the worker measures its own cap only around the adapter run.
- The approval list / Home / watch show `action_summary` verbatim (the exact command), the countdown, and deny-on-expiry as today.

**Voice (both platforms)**
- Recorder auto-stop at the cap is handled exactly like a manual stop: the recorder reports `onAutoStop` and the view-model continues to transcription. A clip is never discarded by a cap.
- The watch shows the transcript with **Confirm / Retry** before anything is sent; nothing is auto-submitted. Confirm → `POST /v1/assistant/turns {source: "watch"}`. An answer is shown and spoken (TTS, mute respected). A proposed task is shown as `"<project_name>: <instruction>"` with **Run / Cancel**; Run → `POST /v1/tasks` and the watch tracks the task id in its list.
- Watch PCM fallback: if the AAC recorder fails to start, retry once with Linear PCM 16 kHz mono (`.wav`, `audio/wav`); the backend accepts `audio/wav` (STT mock and OpenAI).
- The phone chat sends through `/v1/assistant/turns {source: "phone", conversation_id}`; the answer is appended as the assistant message; a proposed task is shown as an inline card with **Create task / Dismiss** (Create → `POST /v1/tasks`, then a banner with the short id; the Tasks tab shows it).
- Watch background refresh: `WKApplication.shared.scheduleBackgroundRefresh(withPreferredDate:)` ~15 min ahead is scheduled when the scene goes inactive/background and again after each background refresh; refresh fetches tasks + pending approvals and fires the approval haptic when a new approval id appears.

## 14. Phase 6 decisions (2026-12-04) — hardening

**Sessions and tokens**
- `DeviceSession` gains `refresh_expires_at` (= issue time + `REFRESH_TOKEN_TTL`, default 30 d) and `previous_refresh_hash`. Refresh with an expired refresh token → 401 `refresh token expired`. Reuse detection: presenting a refresh token whose hash equals `previous_refresh_hash` of a session that has already rotated revokes **all** sessions of that device (`revoked_at`) and returns 401 `refresh token reuse detected`; audit `session.reuse_detected`. Access TTL unchanged (1 h).
- Worker token rotation: `POST /v1/workers/{id}/token/rotate` (worker auth, own id) returns `{worker_id, worker_token}`; the previous token stays valid for `WORKER_TOKEN_GRACE_SECONDS` (default 60) via `Worker.previous_token_hash` / `previous_token_expires_at`, then dies. Worker side: `python -m worker.rotate --write-env .env` (rewrites `WORKER_TOKEN`, never prints it).
- `DELETE /v1/workers/{id}` (device auth, owner): sets `revoked_at`; the token is rejected from then on (heartbeat/next-task → 401), the worker's heartbeat-failure path stops it; tasks `claimed`/`running` by that worker are returned to `queued` by the existing stale-lease recovery. Returns 204; unknown or foreign → 404.
- Server kill switch: `POST /v1/workers/{id}/pause` and `/resume` (device auth, owner) set/clear `Worker.paused_at`. A paused worker's `next-task` always returns 204 and its heartbeat response carries `{"ok": true, "paused": true}`; the worker logs it and does not claim. `WorkerOut.paused: bool`. iOS Connections gets Pause/Resume/Remove on each worker row.
- Rate limiting on the three unauthenticated routes (`/v1/auth/device/pair/finish`, `/v1/workers/pair/finish`, `/v1/auth/token/refresh`): in-process token bucket per client IP, `RATE_LIMIT_PER_MINUTE` (default 10, burst 10) → 429 with `Retry-After`. Tests set a low limit and assert the 429.

**Device identity**
- Both Apple apps generate a real P-256 keypair with CryptoKit on first launch, keep the private key in the Keychain (`lv.assistant.device-key`, this-device-only, never synced), and send the public key at pairing as base64 of the 65-byte X9.63 representation. The backend validates that shape (base64, 65 bytes, leading `0x04`) at `pair/finish` → 422 otherwise, stores it, and exposes `public_key_fingerprint` (first 16 hex of sha256) on `DeviceOut`. **The backend does not yet verify signatures**: the key is identity evidence and the hook for future proof-of-possession; documented as such in `docs/threat-model.md`. The dev bootstrap route keeps `public_key="dev"`.

**Audio**
- `POST /v1/audio/transcriptions`: `AUDIO_MAX_BYTES` (default 2 MiB) → 413; content-type allowlist `audio/m4a, audio/mp4, audio/x-m4a, audio/aac, audio/wav, audio/x-wav, audio/mpeg, application/octet-stream` → 415 otherwise. Clips are **not stored by default** (`AUDIO_RETENTION_SECONDS=0`: transcribe from memory, never written to the blob store). When > 0, the clip is recorded in `audio_clips` (`id, device_id, storage_key, size, created_at`) and the scheduler deletes rows and blobs older than the retention each tick (`BlobStore.delete(storage_key)` is added). The mock TTS keeps returning WAV; the contract lists `audio/wav` for mock and `audio/mpeg` for the real providers and the backend sets the real media type per provider.

**Push (PUSH-01)**
- `PUT /v1/devices/{id}/push-token` (device auth, own device only, else 403) body `{token, platform: "ios"|"watchos", environment: "sandbox"|"production"}` stores `push_token`/`push_platform`/`push_environment`/`push_updated_at` on `Device`. `DELETE` clears it.
- `app/push/`: `PUSH_PROVIDER=mock|apns` (default mock, which records sends in memory for tests and logs at INFO). APNs: HTTP/2 token auth with `APNS_KEY_ID`, `APNS_TEAM_ID`, `APNS_KEY_P8` (or `APNS_KEY_PATH`), `APNS_TOPIC` (= bundle id; the watch app's topic is `<bundle>.watchkitapp`), host per environment; optional extra `push = ["httpx[http2]>=0.27", "PyJWT[crypto]>=2.8"]`. 410/`BadDeviceToken` clears the stored token.
- Sends are **silent** (`{"aps": {"content-available": 1}}`, no job data) to every registered device of the owner on `task.awaiting_approval` and on every terminal state (`completed|failed|canceled|expired`), from `set_state`/`submit_result` via a `push.notify_owner(session, user_id, reason)` hook that never raises. Apps keep refetching authoritative state on wake (unchanged).
- iOS registers the token through the endpoint on launch when paired and right after pairing; the watch does the same via `WKApplicationDelegate.didRegisterForRemoteNotifications(withDeviceToken:)` (best effort; watchOS budgets background pushes).

**Operations**
- `infra/deployment/windows/`: `install-backend-task.ps1` and `install-worker-task.ps1` register Scheduled Tasks (`schtasks`, run at logon, restart on failure, working directory = the service dir, `python -m uvicorn …` / `python -m worker.main`), plus `uninstall-*.ps1`; README section "Start on boot (Windows)". No third-party service wrapper.
- Secret storage: `keyring` optional extra in both services. Backend `SecretStore` reads provider keys from the OS credential store when `SECRETS_BACKEND=keyring` (service `assistant-backend`, username = the variable name), env/`.env` otherwise. Worker: `WORKER_SECRETS_BACKEND=keyring` reads `WORKER_TOKEN` and `ANTHROPIC_API_KEY` from service `assistant-worker`; `python -m worker.pair … --write-keyring` and `python -m worker.rotate --write-keyring` store there instead of `.env`. The `.env` path remains the default and documented.
- Mock adapter: in `WORKER_MOCK_MODE=auto` the failure/timeout modes are selected **only** by an explicit tag at the start of the instruction (`[mock:failure]`, `[mock:timeout]`); plain words like "failing" or "hang" no longer change behaviour. `scripts/e2e_demo.py` uses the tags.

**Contracts and API polish**
- `contracts/openapi.yaml`: replace every `nullable: true` with OpenAPI 3.1 type unions (`type: [string, "null"]`); add `decided_by`, `granted_capabilities`, `max_runtime_seconds`, `requires_review`, `public_key_fingerprint`, `paused`, the push-token, pause/resume, delete-worker, token-rotate, export and delete-me routes; `TaskCreate` bounds (`instruction` ≤ 8000 chars, `max_runtime_seconds` 30–86400, `client_request_id` ≤ 128) enforced server-side (422). Worker events with a `type` outside the allowlist → 422 (already enforced; add the contract enum and a test). CI's `openapi-spec-validator` step must pass.
- `GET /v1/tasks?limit=&before=`: default 50, max 200, newest first, `before` = a task `created_at` cursor; the response stays a JSON array and the next cursor is returned in the `X-Next-Before` header (clients ignore it for now).
- `GET /v1/me/export` returns a JSON document of the owner's data (user, devices without keys, projects without paths, tasks + results, conversations + messages, approvals, audit events of their own) — never tokens, hashes or provider keys. `DELETE /v1/me` revokes every session and token, deletes the owner's rows and blobs, returns 204; the app signs out locally afterwards. Both audited.

**Apple polish**
- Settings: "Export my data" calls the export and presents a share sheet with the JSON file; "Delete all my data" calls `DELETE /v1/me` after the confirmation dialog, then signs out (tokens cleared). `TasksView` filter stays local over the unfiltered store (already fixed; keep the test).
- WatchConnectivity: a snapshot pushed before activation completes is queued and sent from `activationDidCompleteWith`, so the first snapshot is never dropped (both directions where applicable).
- Connections: worker rows get Pause/Resume and Remove (confirmation), showing `paused`.

**CI**
- `.github/workflows/ci.yml` runs on `main`, `review/**` and pull requests; adds an `e2e` job (ubuntu, `python scripts/e2e_demo.py` with a git identity configured; the script already starts both services) and an `apple-host-tests` job on `macos-26` running `swift test --package-path apps/apple/AssistantKit` (the repo is public, so macOS minutes are free). `ci-ok` needs both.

**Docs**
- `docs/threat-model.md` and `docs/release-checklist.md` are refreshed to the implemented state (what is enforced, what is not: no signature verification, no realtime voice, mock providers by default); `docs/STATUS.md` lists Phase 6; `docs/runbooks.md` gains revoke/pause/rotate/delete-me procedures.

## 9. Test IDs the suite must cover (from blueprint §14)

AUTH-01/02/03, PAIR-01, JOB-01..04, CODE-01..05, APR-01/02, VOICE-01..03, WATCH-01..03, PUSH-01, PRIV-01/02, UPDATE-01. Backend+worker own the server-side ones; Apple owns the client-side UI-state ones.
