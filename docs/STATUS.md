# STATUS — what is real, what is verified, what is stubbed

_Last updated: 2026-12-25. This file is deliberately honest: it distinguishes code that runs and was tested on this machine from source that still needs a Mac/device, and from scaffolds that need credentials or further work._

## Verified on this machine (Windows, offline, no API keys)

| Component | How verified | Result |
|---|---|---|
| Backend unit + security suite | `pytest` in `services/backend` | **24 passed**, ruff clean |
| Worker unit + sandbox suite | `pytest` in `services/pc-worker` | **38 passed, 1 skipped**, ruff clean |
| **End-to-end backend ↔ worker** | `python scripts/e2e_demo.py` | **14/14 checks** |

The end-to-end run stands up the real FastAPI backend and the real PC worker as live
processes and drives the full loop against a disposable git repo:

- `created → validated → queued → claimed → running → analyzing → modifying → test_run.completed → diff.ready → completed`
- The worker edits an **isolated `ai/task-<uuid>` git branch** (via `git worktree`), runs the project's **real** test command, and submits a **machine-verified** `CodingResult` (real changed-files list, real test exit code) — the model's self-report is never trusted as evidence.
- **Idempotency** (JOB-01): same `client_request_id` → one task.
- **Truthful failure** (CODE-04 path): a failing job ends `failed`, not a fake success.
- **Cancellation** (JOB-03): an external cancel drives the task to `canceled` and the worker stops.

Re-run any time: `python scripts/e2e_demo.py` (exit 0 = all pass).

### Integration bugs found and fixed during this pass
These were real defects surfaced by running the pieces together (not caught by per-component unit tests):

1. **Blob store exceeded Windows `MAX_PATH` (260 chars).** The deeply-nested workspace path + a 64-char content-hash filename pushed result-blob writes over the limit → every `POST /result` 500'd → `result: null` on completed tasks. Fixed `app/blobs/store.py` to use Windows extended-length paths (`\\?\`). Portable anywhere deep.
2. **Worker couldn't read its own task state.** `GET /v1/tasks/{id}` accepted only device auth, so the worker's cancel-detection poll (worker token) got 401 every time and could never see an external cancel. Added a device-OR-worker principal (`app/security.py`), scoping a worker to its own assigned task.
3. **No SQLite `busy_timeout`.** Under the threaded server + separate worker process, concurrent writers could hit `SQLITE_BUSY`. Added `PRAGMA busy_timeout=5000`.

## Source-only — must be built on a Mac (cannot compile on Windows)

`apps/apple/` — complete Swift 6 / SwiftUI source: `AssistantKit` shared package, the iOS 6-section app, and the **independent** watchOS app. Host-runnable `swift test` covers client-side logic (AUTH-02 refresh, APR deny-on-expiry, VOICE-01 fallback, WATCH-02 no-false-submission, Codable round-trips vs the contract fixtures). See `apps/apple/README.md` for Xcode assembly. **Not compiled or run here.** Hardware-only checks (on-wrist mic/haptics/battery, complication render, live APNs/SSE, real pairing keypair) are noted in that README and require a physical Watch SE 2. Reminder: that device's ceiling is **watchOS 26** (watchOS 27 drops it) → targets watchOS 10 / iOS 17.

## Scaffolds / stubs (clearly marked in code; mock path is the default and complete)

- **Claude Agent SDK (Tier 2) worker adapter** — `services/pc-worker/worker/adapters/claude_agent_sdk.py`. Real Tier-2 path using the `claude-agent-sdk` package, model `claude-opus-5-5`. The exact SDK entry points are marked `# UNVERIFIED:` and must be pinned/verified against the installed package version. Needs `ANTHROPIC_API_KEY` in the OS credential store; never committed, never placed in a prompt/log. **Default adapter is `mock`** and is fully functional.
- **Backend provider adapters** — `app/providers/`: `AnthropicChatModel` (Messages API, `claude-opus-5-5`), `OpenAISTT` (`gpt-transcribe`), `ElevenLabsTTS`, `OpenAITTS`. Each needs its key + `*_PROVIDER` config; all default to deterministic mocks so the system runs offline.
- **OAuth integrations** (`/v1/integrations/*`) — phase-3 stubs: placeholder authorize URL/state; need real client registration, callback handling, and encrypted token storage.
- **Realtime voice** — not implemented; push-to-talk STT→LLM→TTS is the MVP path. Realtime is a documented phase-2 upgrade (see `contracts/RESEARCH_FACTS.md`).

## Full review (2026-12-04) and fix progress

A four-way independent review found ~45 issues, a dozen of which block any real on-device use. **The complete findings and the six-phase fix plan are in [REVIEW_AND_FIX_PLAN.md](REVIEW_AND_FIX_PLAN.md)** — treat that as the authoritative status until it is worked through.

**Phases 1 + 2 implemented** (branch `review/mvp-fix-plan`): backend URL entry before pairing on both devices, operator CLI for the first pairing code (`python -m app.cli pair-code`), "Pair another device" / "Pair a PC" screens, `python -m worker.pair`, dev routes off by default, lowercase codes; finalization only via the result, scheduler (stale-lease recovery, queued TTL, runtime backstop), SSE tail, `GET /v1/approvals`, atomic claim + ownership checks, atomic event sequence, long-poll `next-task`, `Idempotency-Key`, per-attempt branches, worker stop states / kill switch / heartbeat-failure cancel, process-tree kill. Verified on this machine: backend **56** tests, worker **62** tests, e2e **20/20** including a live crash-recovery drill (`scripts/e2e_demo.py`). The Apple changes add 15 host tests and are compiled by the TestFlight workflow (not on this machine). First-run procedure: [FIRST_RUN.md](FIRST_RUN.md).

**Phase 3 implemented** (same branch): real artifacts — the worker uploads the actual patch (untracked files included) and one log per command before submitting its result; `POST/GET /v1/tasks/{id}/artifacts[/{id}]` (5 MB cap, owner-scoped) and `TaskDetail.artifacts`; edits are kept as a branch-local commit only when `git_commit` is granted (`commit_created` from evidence), otherwise the per-attempt branch is cleaned up and the patch is the record; results the backend can't accept are spooled and re-submitted idempotently. iOS: New-task composer (project picker, capability toggles, runtime cap), Add project, context-preserving Retry, diff/log viewer. Verified here: backend **67**, worker **78**, e2e **26/26**.

**Phase 4 implemented** (same branch): the real Claude Agent SDK adapter is now confined per `BUILD_SPEC.md` §12 rather than scaffolded. The `PreToolUse` hook is the authority (explicit `tools` list from the granted capabilities; Bash only for the project's allowlisted commands, parsed and prefix-matched; paths resolved inside the worktree with symlinks followed; secret globs denied; `WebFetch`/`WebSearch` only with `network_access`); `disallowed_tools` blocks push/commit/remote, curl/wget/`Invoke-WebRequest`, ssh/scp, `rm -rf` and secret files on top. The worker scrubs secret-hinted variables from its own environment at startup and hands the SDK only `ANTHROPIC_API_KEY` via `env=`; `max_turns`/`max_budget_usd` cap spend; an error `ResultMessage` is a `failed` task (never a false success); cancel sends `interrupt()` before teardown and kills the CLI process tree. Evidence snapshots of `HEAD` and remote refs before/after the run turn an unauthorized commit or push into `failed`; `commit_created`/`pushed` are derived from them. `run_tests`/`run_build` are enforced in `run_command`; allowlisted executables resolve to absolute paths at startup (refuse to start otherwise); worktrees live under a worker-owned directory (short path on Windows); tool caches are excluded from the patch. Verified here: worker **109** tests (16 against a fake SDK asserting the exact `ClaudeAgentOptions` and the hook decision table; the real package is not installed on this machine), backend **67**, e2e **26/26**. Enabling it with an API key: [FIRST_RUN.md](FIRST_RUN.md) "Enabling real Claude". **Not yet run against the real SDK/API** — first real run is the next on-device check.

**Phase 5 implemented** (same branch): the voice journey and the approval loop now close end to end. `POST /v1/assistant/turns` is the intent step: the chat provider answers, or proposes a `coding.request` for a project the owner has; nothing is enqueued until the human confirms and the client creates the task. `assistant.query` tasks are answered inline and never claimed. The worker asks for approval (`task.awaiting_approval`, exact `git push origin <branch>`) only when `git_push` is granted, a commit exists and `origin` is configured; it pushes only on an approval whose `action_hash` matches, `pushed` stays evidence-based, rejection returns the task to `running` and completes without a push, expiry is deny-by-default, and the approval wait does not count against the runtime cap. The Anthropic chat adapter no longer sends `system: null` or a duplicated user turn; `GET /v1/conversations` exists. Apple: recorder auto-stop continues like a manual stop on both platforms; the watch shows the transcript with Confirm/Retry, then an answer (spoken, mute respected) or a proposed task with Run/Cancel; PCM fallback for the watch recorder; watch background refresh scheduled with an approval haptic; phone chat goes through the intent step with an inline "Create task" card. Verified here: backend **85**, worker **127**, e2e **34/34** (approve → real push into a bare origin with ref evidence; reject → no push). Apple code adds 22 host tests and is compiled only by the TestFlight workflow. **Not yet run on the Watch** (pairing still pending on the user's device) and not yet against the real chat provider.

**Phase 6 implemented** (same branch): hardening. Backend: refresh-token expiry and reuse detection (reuse revokes every session of the device), worker token rotation with a grace window, `DELETE /v1/workers/{id}`, server-side pause/resume (kill switch honoured by the worker), rate limiting on the three unauthenticated routes, P-256 device public-key validation at pairing with a fingerprint on `DeviceOut`, audio upload cap + content-type allowlist + retention (clips not stored by default), push-token endpoint and a silent APNs sender (mock by default; sends on approvals and terminal states), task-list pagination, `TaskCreate` bounds, event-type allowlist, `GET /v1/me/export`, `DELETE /v1/me`. Worker: pause/revoke handling, `python -m worker.rotate`, keyring secret backend, mock failure/timeout modes only by explicit `[mock:…]` tags. Ops: Windows start-on-boot scripts (`infra/deployment/windows/`), CI now runs on `review/**`, the e2e proof and `swift test` on a macOS runner. Apple: real CryptoKit P-256 device key in the Keychain, push-token registration on both platforms, Pause/Resume/Remove for workers, Export/Delete my data, first WatchConnectivity snapshot no longer dropped. Contracts pass `openapi-spec-validator`; threat model, release checklist and runbooks rewritten to the implemented state. Verified here: backend **121**, worker **147**, e2e **35/35**; Apple adds 30+ host tests (compiled by CI). **Not enforced yet:** signature verification of the device key (identity evidence only). **Push needs the Push Notifications capability** on the App ID and profiles; until then APNs registration fails and Settings says so.

## Not there yet

- No conversation retention: messages stay until "Delete all my data" (the Settings stepper is disabled and says so).
- Push: the backend and app code exist, but the apps are built without the Push Notifications capability.
- The app and Watch have not been used on real hardware against a real backend; the first run with the real Claude SDK is still to do.

## How to run everything

```powershell
# Backend
cd services/backend; python -m venv .venv; .\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"; python -m app --port 8077   # python -m app, not bare uvicorn (Windows accept bug)
# Worker (new terminal) — mock adapter, no keys needed
cd services/pc-worker; python -m venv .venv; .\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"; python -m worker.main
# Full automated proof (starts both itself, tears down):
python scripts/e2e_demo.py
```
