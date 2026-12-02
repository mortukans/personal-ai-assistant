# Runbooks

Blueprint-stage procedures. They name the API surface in `contracts/openapi.yaml` and flag where a capability is not yet in the contract. Verify each step against the running build before relying on it.

## 1. Worker offline (recovery)

Symptoms: tasks sit in `queued`; worker `last_heartbeat` is stale; a `claimed`/`running` task shows lease expiry.

1. Check the PC: powered, awake (disable sleep), network up, worker process running (`scripts/dev-worker.ps1` or its service).
2. Check worker logs for auth errors (401 = token revoked/rotated, see runbook 3) or connection errors to `BACKEND_URL`.
3. `GET /v1/workers` to confirm heartbeat resumes after restart.
4. Queued tasks are picked up automatically once the worker returns. Do not resubmit; the same `client_request_id` returns the same task.
5. For a task that was `running` when the worker died: **do not blindly re-run.** Inspect the worktree `ai/task-<uuid>` on the PC and confirm no stale process is running, then let lease-expiry recovery proceed, or cancel (`POST /v1/tasks/{id}/cancel`) and resubmit with a new `client_request_id`.
6. If it will be down long, tasks may reach `expired`; tell the user honestly rather than showing success.

## 2. Lost or stolen device

1. From another paired device or admin path: `GET /v1/devices`, identify the device.
2. `DELETE /v1/devices/{device_id}` to revoke (sets `revoked_at`; sessions rejected).
3. Review recent tasks/approvals from that device (audit events: `actor_id` = device id). Reject or cancel anything pending; pending approvals expire to deny anyway.
4. If it held a pending or recent `git_push` approval, inspect the remote and branch.
5. Re-pair a replacement via `POST /v1/auth/device/pair/start` / `finish`.
6. If the lost device was your only one, you need the backend admin/dev path to authenticate; document how you recover that before the pilot (gap: not specified in the contract).

## 3. Rotate worker credentials

Use when a PC may be compromised, a token leaked, or on schedule.

1. Pair a new worker: `POST /v1/workers/pair/start` then `finish` on the PC; store the new worker token in the OS credential store or the git-ignored `.env`, never in git.
2. Switch the worker to the new token and confirm heartbeat on the new `worker_id`.
3. Revoke the old worker so its token stops working (`workers.revoked_at`). Gap: `openapi.yaml` currently has no `DELETE /v1/workers/{id}`; until it exists, revoke by direct DB update by the operator, and add the endpoint.
4. Re-register projects on the new worker (path mapping is local to the worker).
5. If compromise is suspected, also rotate provider keys (`ANTHROPIC_API_KEY`, STT/TTS) and review recent task diffs.

## 4. Emergency kill switch

Goal: stop all execution immediately.

1. **Stop the worker process on the PC** (or disconnect the PC from the network). Because the worker is outbound-only, this alone severs execution.
2. Revoke the worker token (runbook 3, step 3) so it cannot reconnect.
3. Cancel queued/running tasks: `POST /v1/tasks/{id}/cancel` for each; verify none remain `queued`.
4. Optionally stop the backend (or block its listener) to halt all clients.
5. Gap: there is no single global kill-switch endpoint in the contract. Consider a backend setting that refuses `next-task` claims and new coding tasks.
6. Afterwards: inspect worktrees `ai/task-*`, check remotes for unexpected pushes, then follow incident response.

## 5. Incident response skeleton

1. **Detect and declare:** note time, who, and the trigger (alert, user report, odd approval). Assign one incident lead.
2. **Contain:** apply the kill switch (runbook 4) and/or revoke affected devices (runbook 2) and workers (runbook 3). Preserve evidence first: do not delete logs, DB, or worktrees.
3. **Scope:** use `audit_events` (actor, action, resource, outcome) and `task_events` to establish what ran, what was approved, and what left the PC (pushes, network). Check provider key usage dashboards.
4. **Eradicate and recover:** rotate every credential in scope (worker, device sessions, provider keys), rebuild or clean the PC worker environment if needed, restore from verified backup if data integrity is in doubt ([backup guide](../infra/backup/README.md)).
5. **Communicate:** inform affected users plainly; if third-party data was exposed, follow applicable legal obligations.
6. **Review:** write a blameless post-incident note: timeline, root cause, what detection missed, and action items; add or fix tests and update [`threat-model.md`](threat-model.md).
