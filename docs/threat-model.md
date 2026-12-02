# Threat model

Blueprint-stage. Contract: [`BUILD_SPEC.md`](../BUILD_SPEC.md) sections 0, 7, 9. Principle: the backend is the policy authority; clients are untrusted; the worker is high-risk; model output is untrusted until checked against policy.

Scope note: the ten abuse cases below are written from the BUILD_SPEC invariants (the v1.1 blueprint document itself is not in this repo), so wording may differ from the blueprint. Test IDs come from BUILD_SPEC section 9, which lists the IDs by family; the precise ID-to-case assignment below is the intended mapping and **must be verified against the actual test names** as the suites land. "No ID" means BUILD_SPEC section 9 has none that clearly fits, so a test should be added.

## Abuse cases

| # | Abuse case | Mitigation | Test IDs |
|---|---|---|---|
| 1 | **Stolen or lost device** uses its token | Device-bound short-lived access token + rotating refresh token; `DELETE /v1/devices/{id}` revokes (`revoked_at`); revoked sessions rejected | AUTH-01/02/03, PAIR-01 |
| 2 | **Cross-user access** (IDOR) to tasks/projects/devices | All lists owner-scoped; cross-user returns 403 with no metadata leak | AUTH-0x (verify), PRIV-01/02 |
| 3 | **Replayed or duplicated task submission** (network retry) causes duplicate destructive run | `client_request_id` idempotency; unique `(owner_id, idempotency_key)`; same id returns same task, one queue entry | JOB-01..04 |
| 4 | **Path traversal / symlink escape** via mobile-supplied path | Clients never send paths; `project_id` maps to an absolute path only on the worker; reject traversal, symlinks outside allowlisted roots | CODE-01..05 |
| 5 | **Prompt injection** via repo content (README, issues, source) elevates tool scope | Repo content treated as untrusted; never widens granted capabilities; policy decides, not the model | CODE-01..05 |
| 6 | **Model self-authorizes** a push/commit/deploy | LLM can request, not authorize; `git_push`/commit/deploy need separate fresh approval, never implied by submission | APR-01/02 |
| 7 | **Approval replay, tampering or stale approval** | Approval bound to `action_hash`, nonce, `expires_at`; deny on expiry; single decision | APR-01/02 |
| 8 | **Arbitrary command execution on the PC** (shell injection) | Executable allowlist with validated args; never `shell=True` with model/user text; fresh worktree `ai/task-<uuid>` | CODE-01..05 |
| 9 | **False success / lost work**: crashed worker, expired lease, re-run of destructive step | Completed only with machine-verified evidence; leases + heartbeat; recovery only after old process confirmed stopped; per-task monotonic event sequence | JOB-01..04 |
| 10 | **Secret leakage**: keys in clients/logs/prompts/git, secrets in model context, voice data over-retention | Keys only in backend secret store / OS store; secrets and prod config excluded from model context; redacted audit detail; retention policies; APNs carries no payload data | PRIV-01/02, VOICE-01..03, PUSH-01 |

Other BUILD_SPEC test families: WATCH-01..03 (client UI-state, Apple-owned), UPDATE-01 (client/server version compatibility). No dedicated ID exists for: raw PC port exposure (a deployment rule, see `infra/deployment/README.md`) and worker token rotation/revocation.

## Security invariants checklist (BUILD_SPEC section 7 plus section 0)

Tick when a passing test (or verified control) exists, not when code is written.

- [ ] Project `project_id` to absolute path exists only on the worker; mobile never supplies a path (CODE-01..05)
- [ ] Path traversal, symlink escapes and paths outside allowlisted roots are rejected (CODE-01..05)
- [ ] Coding runs on a fresh isolated branch/worktree `ai/task-<uuid>` (CODE-01..05)
- [ ] `git_push`/commit/deploy require a separate, fresh approval (APR-01/02)
- [ ] Approval deny-on-expiry; nonce and `action_hash` checked (APR-01/02)
- [ ] Worker executes only an allowlist of executables with validated args; no `shell=True` with raw text (CODE-01..05)
- [ ] Secrets and production config excluded from model-readable context by default (PRIV-01/02)
- [ ] Repo content treated as untrusted; never elevates tool scope (CODE-01..05)
- [ ] An LLM cannot authorize its own action (APR-01/02)
- [ ] No false success: completed only with persisted machine-verified evidence (JOB-01..04)
- [ ] Idempotent task creation; no duplicate destructive execution (JOB-01..04)
- [ ] Lease expiry never triggers blind re-execution (JOB-01..04)
- [ ] Owner-scoped lists; cross-user is 403 with no metadata leak (AUTH-01/02/03, PRIV-01/02)
- [ ] Worker token has a distinct scope (`worker:*`) and cannot call device endpoints, and vice versa (AUTH-01/02/03)
- [ ] No secrets in clients, logs, prompts or git (PRIV-01/02; also gitignore and CI)
- [ ] Worker is outbound-only; no inbound port (deployment rule; no test ID)
- [ ] Event sequence monotonic with no loss/duplicates on reconnect (JOB-01..04)

## Residual risks (not mitigated by design)

- Compromised backend host exposes all stored conversations and can mint approvals; mitigate with host hardening, backups encrypted, minimal retention.
- A malicious but approved action is still executed; approval UX must show the real `action_summary` and diff.
- Worker runs on a personal PC; allowlist and worktree isolation reduce, not remove, blast radius. No OS-level sandbox is claimed.
- Third-party STT/TTS/LLM providers see the content sent to them.
