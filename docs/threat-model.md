# Threat model

Implemented-state edition (Phase 6, 2026-12-04). Contract: [`BUILD_SPEC.md`](../BUILD_SPEC.md) sections 0, 7, 9 and 14. Principle: the backend is the policy authority; clients are untrusted; the worker is a high-risk execution environment; model output is untrusted until checked against policy.

Every "enforced" claim below names the backend test that proves it (`services/backend/tests/`), or the worker test suite for worker-side controls. "Not enforced" means exactly that: the design calls for it and it is not implemented yet.

## What is enforced today

| Control | Mechanism | Tests |
|---|---|---|
| Device sessions are short-lived and rotate | Access token 1 h (`ACCESS_TOKEN_TTL`); refresh token 30 d (`REFRESH_TOKEN_TTL`, sliding on each rotation); only SHA-256 hashes stored | `test_flow::test_token_refresh_rotates`, `test_phase6::test_refresh_sets_lifetime_and_rotates_previous_hash`, `test_expired_refresh_token_is_401` |
| Refresh-token reuse (theft / replay) | Presenting a refresh token that a session already rotated away revokes **every** session of that device and audits `session.reuse_detected`; the device must pair again | `test_phase6::test_refresh_reuse_revokes_every_session_of_the_device` |
| Device revocation | `DELETE /v1/devices/{id}` and `python -m app.cli revoke-device` set `revoked_at` on the device and its sessions | `test_cli`, `test_phase2` |
| Worker token lifecycle | Distinct worker scope; `DELETE /v1/workers/{id}` revokes (401 on heartbeat / next-task); `POST …/token/rotate` with a `WORKER_TOKEN_GRACE_SECONDS` (60 s) overlap; a revoked worker's claimed/running tasks are re-queued by stale-lease recovery with the destructive guard intact | `test_auth::test_auth_03_revoked_worker_claim_denied`, `test_phase6::test_worker_token_rotate_with_grace_window`, `test_delete_worker_revokes_token_and_recovery_requeues_its_task`, `test_delete_worker_keeps_destructive_guard` |
| Server kill switch | `POST /v1/workers/{id}/pause` / `resume`; a paused worker's `next-task` is always 204 and its heartbeat carries `paused: true` | `test_phase6::test_pause_and_resume_worker` |
| Brute force on unauthenticated routes | Per-client-IP token bucket (`RATE_LIMIT_PER_MINUTE`, default 10/min, burst 10) on `pair/finish` (device + worker) and `token/refresh`; 429 + `Retry-After`. In-process only (one backend process) | `test_phase6::test_rate_limit_*` |
| Pairing codes | Single use, 5 min TTL, case-insensitive; the dev bootstrap route is off by default | `test_pairing`, `test_phase2::test_dev_routes_off_by_default` |
| Device identity evidence | `pair/finish` accepts only a base64 65-byte X9.63 P-256 public key (422 otherwise); `public_key_fingerprint` on `DeviceOut`; the key never leaves the backend | `test_phase6::test_pair_finish_validates_p256_public_key_shape`, `test_public_key_fingerprint_on_device_out` |
| Owner scoping / IDOR | Every list and detail route is owner-scoped; cross-user is 403 (or 404 for revoke/pause of a foreign worker) with no metadata leak | `test_auth::test_auth_02_*`, `test_artifacts::test_cross_user_*`, `test_phase5::test_turn_conversation_scoping` |
| Idempotent task creation | `(owner_id, client_request_id)` unique; same id = same task; different payload under the same id = 409 | `test_jobs::test_job_01_*`, `test_phase2::test_create_replay_with_different_payload_is_409` |
| Input bounds | `instruction` ≤ 8000 chars, `max_runtime_seconds` 30..86400, `client_request_id` ≤ 128, artifact ≤ 5 MB, audio ≤ 2 MiB, worker event `type` in the contract enum; all 422/413/415 | `test_phase6::test_task_create_bounds_422`, `test_unknown_event_type_is_422`, `test_audio_*`, `test_artifacts::test_over_cap_*` |
| No false success | Only `POST /v1/tasks/{id}/result` finalizes; terminal worker *events* never change state; illegal transitions are 409 | `test_phase2::test_terminal_worker_event_does_not_finalize`, `test_illegal_transition_is_409_envelope` |
| Lease expiry never re-runs blindly | Liveness first, destructive guard (approved `git_write`+ or `git_push` requested ⇒ failed for a human), then re-queue with attempt+1 | `test_jobs::test_job_02_*` |
| Approvals | Bound to `action_hash`, single-use nonce, `expires_at`, deny on expiry; approving a task never approves a later command; `git_push` needs a fresh approval | `test_approvals::*` |
| Model cannot self-authorize | The worker requests approval through `task.awaiting_approval`; the backend creates the Approval; only a device decides; the worker pushes only on `approved` + matching hash | `test_phase5::test_last_approval_*`, worker tests |
| Secrets out of logs and audit | Redaction filter on every log record; registered secrets masked; audit `detail` redacted | `test_privacy::*` |
| Secrets out of model context | Worker scrubs secret-hinted env vars before spawning the SDK; secret globs denied by the `PreToolUse` hook; `setting_sources=[]` | worker tests (Phase 4) |
| Filesystem confinement | Project paths exist only on the worker; `PreToolUse` hook denies reads/edits outside the worktree (symlinks resolved); executable allowlist, no `shell=True` | worker tests (Phase 3/4) |
| Voice data minimisation | Clips are **not stored** by default (`AUDIO_RETENTION_SECONDS=0`, transcribed from memory); with retention on, `audio_clips` rows and blobs are purged by the scheduler | `test_phase6::test_audio_not_stored_by_default`, `test_audio_retention_stores_then_purges` |
| Push carries nothing | Sends are silent (`{"aps": {"content-available": 1}}`), one per registered device, only on `awaiting_approval` and terminal states; a dead token (410 / BadDeviceToken) is cleared; a push failure never fails a task | `test_phase6::test_push_01_*`, `test_push_dead_token_*` |
| Data export / erasure | `GET /v1/me/export` never contains tokens, hashes, device keys, push tokens, provider keys or path keys (asserted by scanning the JSON for the live secret values); `DELETE /v1/me` removes every row and blob and kills every credential | `test_phase6::test_me_export_contains_data_but_never_secrets`, `test_delete_me_removes_rows_and_blobs_and_kills_tokens` |
| Worker is outbound-only | No inbound port on the PC; long-poll claim | deployment rule (`infra/deployment/README.md`); no test |

## What is NOT enforced (known gaps)

- **No proof of possession.** The device public key is validated for shape and fingerprinted, but **no request is signed and no signature is verified**. A stolen bearer token is a stolen session until it expires or is revoked / reuse-detected. Hook for later: sign a server nonce with the device key at refresh and pairing.
- **Rate limiting is in-process.** One backend process is assumed; buckets reset on restart and are not shared. Put a reverse proxy limit in front for anything beyond a personal deployment.
- **No global kill switch.** Pause is per worker; `ENABLE_DEV_ROUTES` aside, there is no "refuse all claims" flag. Pause every worker or stop the backend.
- **Audit rows are deletable with the owner.** `DELETE /v1/me` removes the owner's audit trail (by design for erasure) and leaves a single `me.delete` row.
- **Pushes are best-effort hints.** Silent pushes are throttled by iOS/watchOS budgets and may never arrive; the apps keep polling. APNs sends run synchronously inside the request that changed state (a few hundred ms with a slow network).
- **Providers see content.** The chat/STT/TTS providers (when not mock) receive the user's text/audio. Default is mock; the real adapters are opt-in by env.
- **No OS-level sandbox on the PC.** The `PreToolUse` hook, executable allowlist and worktree confinement reduce the blast radius; they are not a container.
- **SQLite on one host.** A compromised backend host exposes every conversation and can mint approvals. Harden the host, encrypt backups, keep retention low.
- **Refresh lifetime slides.** A device that refreshes at least every 30 days keeps its session indefinitely; revoke it explicitly when lost.

## Abuse cases (unchanged list, status updated)

| # | Abuse case | Status |
|---|---|---|
| 1 | Stolen or lost device uses its token | Mitigated: 1 h access, revoke, reuse detection. Residual: no signature check (see gaps) |
| 2 | Cross-user access (IDOR) | Mitigated, tested |
| 3 | Replayed / duplicated task submission | Mitigated, tested |
| 4 | Path traversal / symlink escape via mobile-supplied path | Mitigated on the worker, tested |
| 5 | Prompt injection via repo content elevates tool scope | Mitigated: policy grants, hook denies; the model never widens scope |
| 6 | Model self-authorizes push / commit / deploy | Mitigated, tested |
| 7 | Approval replay / tampering / stale approval | Mitigated, tested |
| 8 | Arbitrary command execution on the PC | Mitigated by allowlist + hook; no OS sandbox |
| 9 | False success / lost work / destructive re-run | Mitigated, tested |
| 10 | Secret leakage (clients, logs, prompts, git, voice retention, push payload) | Mitigated: redaction, env scrub, no clip storage by default, silent push, export scrubbing |
| 11 | Brute-forcing pairing codes / refresh tokens | Mitigated per IP (in-process); residual for distributed sources |
| 12 | Worker token leaked from the PC | Mitigated: rotate with grace, revoke; keyring extra for storage |

## Security invariants checklist (BUILD_SPEC §7 and §0)

- [x] `project_id` to absolute path only on the worker; mobile never supplies a path
- [x] Path traversal, symlink escapes and paths outside allowlisted roots rejected
- [x] Coding runs on a fresh isolated branch/worktree `ai/task-<uuid>-a<n>`
- [x] `git_push` requires a separate, fresh approval
- [x] Approval deny-on-expiry; nonce and `action_hash` checked
- [x] Worker executes only an allowlist of executables with validated args; no `shell=True`
- [x] Secrets and production config excluded from model-readable context by default
- [x] Repo content treated as untrusted; never elevates tool scope
- [x] An LLM cannot authorize its own action
- [x] No false success: completed only with persisted machine-verified evidence
- [x] Idempotent task creation; no duplicate destructive execution
- [x] Lease expiry never triggers blind re-execution
- [x] Owner-scoped lists; cross-user is 403 with no metadata leak
- [x] Worker token has a distinct scope and cannot call device endpoints, and vice versa
- [x] No secrets in clients, logs, prompts or git
- [x] Worker is outbound-only (deployment rule, no test)
- [x] Event sequence monotonic with no loss/duplicates on reconnect
- [x] Refresh-token expiry and reuse detection
- [x] Worker revoke / rotate / pause
- [x] Rate limits on unauthenticated routes
- [x] Voice clips not retained by default; retention purged
- [x] Silent push only; dead tokens cleared
- [x] Export without secrets; delete-me erases rows, blobs and credentials
- [ ] Device signature verification (proof of possession) — **not implemented**
- [ ] Global kill switch — **not implemented** (per-worker pause only)
