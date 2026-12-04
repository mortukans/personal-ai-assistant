# Full review and fix plan — getting to a fully functional MVP

_Reviewed 2026-12-04. Four independent read-only reviews (backend, PC worker, Apple apps, end-to-end integration) plus targeted verification. Every finding below was confirmed by reading both sides of the seam unless marked **(suspected)**._

## Verdict

The build is real but not yet usable: the backend↔worker loop works under test (24 + 38 unit tests, 14/14 e2e), the apps compile and a build is in TestFlight — and **none of the four user journeys can complete on a device today**. Not because of one bug, but because each layer was built correctly against the contract while the *seams between them* were never exercised. Roughly 45 findings, about a dozen of which block any real use. All are fixable; none require re-architecture.

The MVP being targeted (from the blueprint): pair the phone and watch → speak on the watch → transcript → task → PC worker runs it → status/diff/tests on the phone → cancel or approve gated actions → reopening either app reconstructs truthful state → no false success.

## Status

- **Phase 1 — done** (2026-12-04, branch `review/mvp-fix-plan`): URL entry before pairing (iOS + watch), `app.cli pair-code`, Pair-another-device / Pair-a-PC, `worker.pair`, lowercase codes, dev routes off, Tailscale-HTTPS path documented in `docs/FIRST_RUN.md`.
- **Phase 2 — done** (same): result-only finalization, state-machine edges, scheduler, SSE tail, approvals list, atomic claim/ownership/sequence, `ClaimedTask` fields, long-poll, idempotency, worker stop states/kill switch/heartbeat cancel, per-attempt branches, process-tree kill. Verified: backend 56, worker 62, e2e 20/20 with a live crash-recovery drill.
- **Phase 3 — done** (same day): artifact upload/list/download (5 MB cap, owner-scoped, `nosniff`), `TaskDetail.artifacts`; the worker uploads the real patch (untracked files included) and a log per command, reports real ids, commits on the per-attempt branch only when `git_commit` is granted (evidence-based `commit_created`), deletes the branch otherwise, and spools results the backend couldn't accept; iOS gets a New-task composer, Add project, a context-preserving Retry (Task now echoes `max_runtime_seconds`/`requires_review`), and a real diff/log viewer. Verified: backend 67, worker 78, e2e 26/26.
- **Phase 4 — done** (2026-12-04): the Claude Agent SDK adapter is confined per BUILD_SPEC §12 (explicit `tools` by capability, allowlist-scoped `allowed_tools`, `disallowed_tools`, `PreToolUse` hook as the authority for Bash prefixes / worktree paths / secret globs / network), the worker scrubs secrets from its environment and passes only `ANTHROPIC_API_KEY` to the SDK, error `ResultMessage` -> `failed`, interrupt before teardown + CLI tree kill, turn/budget caps, evidence snapshots turn unauthorized commit/push into `failed`, `run_tests`/`run_build` enforced, absolute executables, worker-owned worktree root (short fallback path on Windows), tool caches excluded from patches. Verified: worker 109 (fake-SDK policy tests; real package not installed here), backend 67, e2e 26/26. First run against the real SDK still to do.
- **Phase 5 — done** (2026-12-04): intent step `POST /v1/assistant/turns` (answer or proposed task; human confirms before any task exists), `assistant.query` answered inline and never claimed, `GET /v1/conversations`, Anthropic adapter fixes; approval loop end to end (worker emits `task.awaiting_approval` for `git push origin <branch>`, pushes only on a hash-matched approval, `pushed` from remote-ref evidence, rejection → `running` and completes without push, expiry denies, wait excluded from the runtime cap); recorder auto-stop on both platforms, watch transcript confirmation + Run/Cancel for proposed tasks, PCM fallback, watch background refresh with approval haptic, phone chat via the intent step. Verified: backend 85, worker 127, e2e 34/34; Apple 22 new host tests (compiled by CI, not here). Watch run on hardware still pending.
- Phases 4–6 — not started.

## What blocks real use (P0)

| # | Finding | Where | Why it blocks |
|---|---|---|---|
| 1 | **The watch cannot reach any backend.** URL frozen at `http://localhost:8077`; no watch UI can change it. | `watchOS/Info.plist:41`, `AppConfig.resolve`, no `backendBaseURLOverride` writer in watchOS | Every watch call fails. |
| 2 | **The phone cannot set the URL before pairing**, and the default is `localhost`. Changing it needs a relaunch. | `RootView` → `OnboardingView` has no URL field; `AppModel.init` resolves once | First-run always "offline". |
| 3 | **No first device can ever get a session.** `pair/start` requires an already-paired device; nothing mints a code; the apps never call the dev bootstrap, which creates a *new user per call* and returns raw tokens no screen accepts. | `routers/auth.py:55-60,144-183`, `OnboardingView.swift:72-81` | Fresh TestFlight install: dead end. |
| 4 | **There is no "Pair another device" screen**, so even a paired phone can't produce a code for the watch. | `ConnectionsView` (revoke only) | Watch can never pair. |
| 5 | **Pairing-code case mismatch.** iOS forces UPPERCASE; backend exact-matches lowercase hex. | `OnboardingView.swift:32,93` vs `auth.py:50-52,83` | Typed code → 404. |
| 6 | **You can't start a coding task from the phone.** No composer, no project picker, no "Add project", no "Pair PC" screen, no worker pairing CLI (the worker's startup message refers to one that doesn't exist). Retry drops `project_id`/`worker_id`. | `HomeView`, `ProjectsView` (read-only), `TaskDetailView:99-104`, `worker/main.py:310` | The core journey can't be initiated. |
| 7 | **Watch voice requests always end `failed`.** The watch submits `assistant.query` with no project; the worker claims any queued task, can't resolve a path, fails it. Nothing anywhere handles `assistant.query`. The watch then speaks its own "Sent. Tracking…" string — never an answer. | `WatchMicViewModel.swift:74-78,97-104`, `service.py:224-235`, `workspace.py:145-147` | Voice journey is a dead end. |
| 8 | **False-success window.** The worker's `task.completed` *event* finalizes the task before the result POST lands → `state: completed, result: null` if the POST fails/retries (observed during the e2e run). | `state_machine.py:59-67`, `service.py:309-311`, `worker/main.py:183-184` | Violates "no false success". |
| 9 | **Stale-lease recovery is never scheduled, and would crash if it were.** Nothing calls `recover_stale_leases`; the state machine has no `RUNNING→QUEUED` edge (only `CLAIMED→QUEUED` is tested), so a real dead worker aborts the whole pass. `max_runtime_seconds`/`expired` are never enforced server-side. | `service.py:446-525,503`, `state_machine.py:29-30`, `main.py` lifespan | Crashed worker ⇒ task stuck forever. |
| 10 | **The phone never sees live updates.** SSE is single-shot (sends backlog, closes); the iOS `TaskStore` consumes it once and never polls. | `routers/tasks.py:116-123`, `TaskStore.swift:79-98` | Timeline is dead until pull-to-refresh. |
| 11 | **Dev routes are on by default.** Anyone who can reach the port mints a worker token + device session. | `config.py:48` | Unsafe to expose. |
| 12 | **The real Claude adapter is unsafe and partly wrong** (verified against the live Agent SDK docs): `allowed_tools` *pre-approves* tools rather than restricting them, so Claude gets unrestricted Bash/Read/Write across the PC; the worker's secrets (`WORKER_TOKEN` etc.) are inherited by the CLI; the API key from `.env` never reaches the SDK; SDK error results are reported as `completed`; every diff is discarded; any retried attempt fails forever (branch-name collision, reproduced). | `worker/adapters/claude_agent_sdk.py`, `workspace.py:33-43,167-171`, `main.py:135,247` | Real Claude runs are unsafe and unreliable. The **mock** loop is fine. |

## What blocks MVP completeness or safety (P1)

- **Approvals can't work end to end.** The worker never emits `task.awaiting_approval`; the backend returns only *undecided* approvals so an approved one disappears; `pushed`/`commit_created` are hard-coded `false`; a rejection flips the task to `failed`, which the worker doesn't treat as a stop signal. (`policy/engine.py:155-159`, `worker/main.py:100-108,250-251`)
- **Diffs can never reach the phone.** Worker emits a fabricated `diff-ref:xxxx`, never uploads the patch (and deletes the worktree); no artifact upload/download endpoints exist. (`worker/main.py:247`, `git_ops.py:94`)
- **No pending-approvals list.** Home/watch only see approvals for tasks whose detail was opened; expired approvals are never filtered. (`AppModel.swift:103-105`, no `GET /v1/approvals`)
- **Worker ignores `max_runtime_seconds`** (contract/backend never send it; always 1800) and hard-codes `requires_review`.
- **Non-atomic claim** (two workers can run the same task); project↔worker binding ignored at claim; **task create doesn't validate `project_id`/`worker_id` ownership** (leaks another user's `path_key`).
- **`emit_event` rollback** on a sequence collision discards the `set_state` it was paired with (**suspected** divergence under races).
- **Hot poll loop:** `next-task` is single-shot and the worker sleeps 0.1 s → ~10 req/s idle.
- **No intent step anywhere** ("answer this" vs "make it a task"); phone chat and watch tasks are two disconnected paths.
- **Recorder auto-stop discards the clip** on both platforms (the next tap starts a new recording); watch submits without showing the transcript.
- **Runtime cap leaks the child `pytest`** (cancel path never kills the process tree); kill switch doesn't stop a running job; result lost if backend unreachable at submit.
- **Anthropic chat adapter** likely 400s (`system: null` sent explicitly) and sends the latest user turn twice.
- **Worker cancel poller** doesn't treat `failed` (rejection) as stop; worker can't read events (`require_device` only).
- Refresh tokens never expire (no reuse detection); worker tokens never rotate; no `DELETE /v1/workers/{id}`; no server-side kill switch; no rate limiting on the three unauthenticated routes.

## Hardening and polish (P2/P3)

Push-token endpoint + APNs sender (currently discarded); real device keypair (stub random bytes; backend never verifies); `last_seen_at` never persisted on read routes; audio uploads uncapped and kept forever; Windows service/start-on-boot missing; OS credential store not implemented; contract drift (`nullable` under OpenAPI 3.1, `decided_by`/`granted_capabilities`/`max_runtime_seconds` missing from schemas, event `type` unvalidated, `TaskCreate` bounds, TTS media type); CI runs neither the e2e script nor `swift test`; `GET /v1/conversations` missing; `/v1/tasks` unpaginated; mock adapter picks "failure mode" if the instruction contains "failing"; Settings export/delete are no-ops; TasksView filter bug; watch background refresh never scheduled; first WC snapshot dropped before activation. Concurrency workarounds added to compile (`nonisolated(unsafe)`, `@unchecked Sendable`) were all checked and are safe at runtime.

## The plan — six increments, each testable

Order is chosen so each phase produces something you can verify on real hardware, and so the dangerous Claude work lands only after the loop is trustworthy.

### Phase 1 — Reach it and pair it (S/M)
Backend URL field on `OnboardingView` and `WatchPairingView` (rebuild session on change; validate scheme; "can't reach host" instead of "offline"). HTTPS via Tailscale (`tailscale serve` / `tailscale cert`) documented as the supported path — no ATS exceptions. First-device bootstrap: `python -m app.cli pair-code` (creates/uses the single owner, prints a device code + worker challenge); dev bootstrap made idempotent and **off by default**; "Pair another device" in iOS Connections (shows a code for the watch); "Pair a PC" screen + `python -m worker.pair <challenge>` CLI. Normalize pairing codes to lowercase on both sides (consider a 6-digit code for the watch).
**Exit:** fresh TestFlight iPhone + Watch SE both paired to the backend over Tailscale HTTPS; PC worker paired via CLI; `GET /v1/me` works from both.

### Phase 2 — Truthful, live state (M)
Finalize only via `submit_result` (terminal worker events become informational or 409). State machine: `RUNNING/AWAITING_APPROVAL → QUEUED` for recovery, `CLAIMED → AWAITING_APPROVAL`, `IllegalTransition → 409`. Scheduler in lifespan: `recover_stale_leases` every `lease/2`, expire queued tasks past a TTL, enforce `max_runtime_seconds` → `expired`. SSE tails new events until terminal; iOS/watch poll as fallback. `GET /v1/approvals?status=pending` (owner-scoped, excludes expired); iOS loads details for awaiting tasks. Atomic claim (`UPDATE … WHERE state='queued'`), project↔worker binding, ownership validation on create, atomic event sequence, `ClaimedTask` carries `max_runtime_seconds`/`requires_review`, real long-poll on `next-task`, `Idempotency-Key` honored.
**Exit:** new backend tests (recovery from `running`, no false-success window, SSE tail, atomic claim) green; e2e 14/14 plus new checks; kill the worker mid-task on a device and watch the phone show `failed`/re-queued within a minute.

### Phase 3 — Real coding tasks from the phone, with diffs (M)
`POST /v1/tasks/{id}/artifacts` (worker) + `GET /v1/tasks/{id}/artifacts/{id}` (device, owner-scoped). Worker uploads the real diff and command outputs before `submit_result`, puts real ids in `artifacts`, branch per attempt (`ai/task-<id>-a<n>`), `prepare()` failures reported as `failed`, edits kept (commit on the worktree branch with a worker identity, documented as `workspace_edit`). iOS "New task" composer (instruction, project picker, capability toggles), "Add project", Retry keeps context, `DiffReviewView` loads the patch.
**Exit:** create a task from the phone → worker runs it → phone shows the real diff and test output.

### Phase 4 — Real Claude, safely (M/L)
Pin `claude-agent-sdk>=0.2.189,<0.3`. Pass the key via `ClaudeAgentOptions(env=…)` and strip secret env vars from the worker process first. Confine: `tools=[…]` to restrict, `allowed_tools` only as scoped rules (`Bash(python -m pytest *)`), `disallowed_tools` for push/commit/curl/wget/WebFetch/WebSearch/secret paths, a `PreToolUse` deny hook for anything outside the worktree or matching `SecretsPolicy`, worktree under `WORKSPACE_ROOTS`. Handle `ResultMessage` (`is_error`/non-`success` → `failed`), remove the `break`, `interrupt()` before teardown, Job-Object/`taskkill /T` on the CLI tree, kill the child tree on `CancelledError`. Evidence-based `commit_created`/`pushed` (HEAD vs `base_head`, remote refs) and fail the task if either happened without authorization. `max_turns`/`max_budget_usd`. Per-tool `task.progress` events. Enforce `run_tests`/`run_build` capabilities; absolute executables; explicit mock-mode field. Tests with a fake `claude_agent_sdk` module asserting the exact options and deny rules.
**Exit:** a real Claude run on the demo repo completes with a verified diff; policy tests prove it cannot read `.env`, push, or escape the worktree; an interrupted run reports `failed`/`canceled`, never `completed`.

### Phase 5 — Approvals, voice and chat (M)
Approval loop: worker emits `task.awaiting_approval` (summary, capability, `action_hash`) when `git_push` is granted, polls `TaskDetail.last_approval` (decided included), pushes only on an approval whose hash matches, treats `failed`/`canceled` as stop. `assistant.query` handled server-side by the chat provider (never enqueued; claim filters `coding.request`); the watch shows the transcript for confirmation, then fetches and speaks the real answer. Intent step: `POST /v1/assistant/turns` → `{answer_text?, proposed_task?}`; the human confirms before any task is created. Fix the Anthropic adapter (`system`, `max_tokens`, duplicated turn). Recorder auto-stop handled on both platforms; PCM fallback on the watch; watch background refresh scheduled; `GET /v1/conversations`.
**Exit:** on the watch, ask a question and hear the answer; say "run tests on project X" → confirm → task runs → `git push` is held for approval → approve from the watch → push happens → `pushed: true` with evidence.

### Phase 6 — Hardening (S/M)
Refresh-token expiry + reuse detection, worker token rotation, `DELETE /v1/workers/{id}` + paused flag (server kill switch), rate limits, audio cap + retention, push-token endpoint + silent push stub, real device keypair (or drop the claim), `last_seen_at` persistence, Windows service (WinSW/schtasks) + keyring, contract/schema alignment, CI runs e2e + `swift test`, STATUS/threat-model refresh, the P3 polish list.
**Exit:** threat-model checklist green; release checklist honest; repo docs match reality.

## Suggested first move
Phase 1 + Phase 2 together: they're small, they unblock every on-device test, and nothing in Phases 3–5 can be verified on hardware without them. Phase 4 is the only one with real risk (it touches what Claude is allowed to do on your PC) and deserves its own careful pass.
