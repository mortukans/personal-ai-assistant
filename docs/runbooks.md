# Runbooks

Procedures against the implemented API (Phase 6, 2026-12-04). Routes are in `contracts/openapi.yaml`; device-auth calls need a paired phone's access token (`Authorization: Bearer …`), worker-auth calls the worker token. Examples use `curl` against `http://localhost:8077`; substitute your HTTPS base URL.

## 1. Worker offline (recovery)

Symptoms: tasks sit in `queued`; `GET /v1/workers` shows `online: false`; a `claimed`/`running` task has an expired lease.

1. Check the PC: powered, awake, network up, worker process running (`python -m worker.main`, or the Scheduled Task from `infra/deployment/windows/`).
2. Check worker logs: `401` = token revoked or rotated past its grace (runbook 3), `paused: true` in the heartbeat = someone paused it (runbook 4), connection errors = `BACKEND_URL`/Tailscale.
3. After restart, `GET /v1/workers` shows `online: true` within one heartbeat.
4. Queued tasks are picked up automatically. Do not resubmit; the same `client_request_id` returns the same task.
5. A task that was `running` when the worker died is handled by the scheduler: liveness check, then the destructive guard (a `git_push` task or an approved `git_write` is **failed for a human**, never re-run), then re-queue with `attempt + 1`. Inspect `var/worktrees/` on the PC if in doubt.
6. Tasks queued longer than `QUEUED_TTL_SECONDS` (24 h) become `expired`. Tell the user; do not fake success.

## 2. Lost or stolen device

1. From another paired device: `GET /v1/devices`, find the device (name, `last_seen_at`, `public_key_fingerprint`).
2. `DELETE /v1/devices/{device_id}` → 204. Its sessions are revoked immediately (`401` on every call). Its push token is on the revoked row and is no longer sent to.
3. If the device had already refreshed from a stolen token, the server may have done this for you: reuse of a rotated refresh token revokes **all** sessions of that device (`audit_events.action = session.reuse_detected`).
4. Review the device's recent actions: `GET /v1/me/export` → `audit_events` where `actor_id` is the device id; `GET /v1/approvals?status=all`. Cancel anything pending (`POST /v1/tasks/{id}/cancel`); pending approvals expire to deny anyway.
5. If it held a recent `git_push` approval, inspect the remote branch `ai/task-<id>-a<n>`.
6. Re-pair a replacement: `POST /v1/auth/device/pair/start` from a remaining device, or on the backend host `python -m app.cli pair-code`.
7. Only device lost: `python -m app.cli pair-code` on the backend host is the recovery path (no other device needed); `python -m app.cli revoke-device <id>` revokes without a phone.

## 3. Rotate or revoke worker credentials

### Rotate (scheduled, or a suspected leak with the PC still trusted)

On the PC, from `services/pc-worker`:

```
python -m worker.rotate --write-env .env        # or --write-keyring
```

This calls `POST /v1/workers/{id}/token/rotate` with the current token, writes the new token (never prints it), and the old token keeps working for `WORKER_TOKEN_GRACE_SECONDS` (60 s) so a running loop can finish its request. Verify with the next heartbeat in the worker log; `audit_events` gains `worker.token.rotate`.

Manual equivalent (shown only to document the shape; the CLI does this):

```
curl -X POST -H "Authorization: Bearer $WORKER_TOKEN" $BASE/v1/workers/$WORKER_ID/token/rotate
# -> {"worker_id": "...", "worker_token": "<new>"}
```

### Revoke (PC compromised, or decommissioned)

1. From a paired phone (Connections → worker row → **Remove**) or: `curl -X DELETE -H "Authorization: Bearer $ACCESS" $BASE/v1/workers/$WORKER_ID` → 204.
2. Effect: the token is rejected at once (`401` on heartbeat and next-task; the worker stops itself after 3 heartbeat failures); its leases are expired so the next scheduler tick (every `LEASE_SECONDS/2`) returns its `claimed`/`running` tasks to `queued` (destructive guard applies). `GET /v1/workers` keeps the row with `revoked_at` set.
3. Pair a new worker: `POST /v1/workers/pair/start` (phone) or `python -m app.cli pair-code --worker` (host), then `python -m worker.pair <challenge> --write-env .env` on the PC.
4. Re-create projects for the new worker (`POST /v1/projects` with the new `worker_id`; the path mapping lives in the worker's `WORKER_PROJECTS`).
5. If compromise is suspected, also rotate provider keys (`ANTHROPIC_API_KEY`, STT/TTS) and review recent diffs/artifacts.

## 4. Pause / resume a worker (server kill switch)

Pause stops a worker from claiming anything new without revoking it.

```
curl -X POST -H "Authorization: Bearer $ACCESS" $BASE/v1/workers/$WORKER_ID/pause    # -> Worker {paused: true}
curl -X POST -H "Authorization: Bearer $ACCESS" $BASE/v1/workers/$WORKER_ID/resume   # -> Worker {paused: false}
```

While paused: `next-task` is always 204, the heartbeat answers `{"ok": true, "paused": true}` and the worker logs it. A task already running continues; cancel it with `POST /v1/tasks/{id}/cancel` if it must stop. Phone: Connections → worker row → Pause / Resume.

### Emergency: stop everything

1. Pause every worker (above) or **stop the worker process on the PC** — it is outbound-only, so that alone severs execution.
2. Cancel queued/running tasks: `GET /v1/tasks?status=queued` and `?status=running`, then `POST /v1/tasks/{id}/cancel` each.
3. If the PC is not trusted, revoke the worker (runbook 3) and rotate provider keys.
4. Optionally stop the backend to halt all clients. There is no single global kill-switch endpoint; pause is per worker.
5. Afterwards: inspect `var/worktrees/`, check remotes for unexpected pushes, then follow runbook 6.

## 5. Delete all my data (`DELETE /v1/me`)

What it does: revokes every device session and worker token of the owner, deletes every row the owner has (devices, sessions, workers, projects, tasks, events, leases, approvals, artifacts, conversations, messages, assistant turns, pairing codes, integrations, memory items, retained audio clips) and their blobs, deletes the owner's audit rows, writes one `me.delete` audit row, and answers 204. It cannot be undone.

1. Export first if anything is wanted: `GET /v1/me/export` (Settings → Export my data on the phone; the JSON never contains tokens, hashes, keys, push tokens or path keys).
2. Call `DELETE /v1/me` (Settings → Delete all my data, after the confirmation). The phone signs out (tokens cleared); the watch's token is dead too and it will show the pairing screen.
3. On the PC, stop the worker; its token is gone. Remove `WORKER_TOKEN` from `.env`/keyring and delete `var/worktrees/` and `var/spool/`.
4. The backend keeps running with an empty owner; the next `python -m app.cli pair-code` creates a fresh owner.

## 6. Audio retention

Default `AUDIO_RETENTION_SECONDS=0`: a clip is transcribed from memory and never written to disk. To keep clips (debugging STT), set a positive value and restart the backend; clips are stored under `var/blobs/audio/` with a row in `audio_clips`; the scheduler deletes rows and blobs older than the retention every tick (`LEASE_SECONDS/2`). Setting it back to 0 purges everything retained on the next tick. Check: `sqlite3 var/assistant.db "select count(*) from audio_clips"` and the contents of `var/blobs/audio/`. The `audio_max_bytes` cap (2 MiB) rejects larger uploads with 413 before anything is read.

## 7. Incident response skeleton

1. **Detect and declare:** note time, who, and the trigger (alert, user report, odd approval). One incident lead.
2. **Contain:** pause/revoke workers (runbooks 3–4), revoke devices (runbook 2). Preserve evidence first: do not delete logs, the DB or worktrees.
3. **Scope:** `audit_events` (actor, action, resource, outcome) and `task_events` establish what ran, what was approved, and what left the PC (pushes, network). Check provider usage dashboards.
4. **Eradicate and recover:** rotate every credential in scope (worker, device sessions, provider keys), rebuild or clean the PC worker environment, restore from a verified backup if integrity is in doubt ([backup guide](../infra/backup/README.md)).
5. **Communicate:** inform affected users plainly; follow legal obligations if third-party data was exposed.
6. **Review:** blameless post-incident note: timeline, root cause, what detection missed, action items; add or fix tests and update [`threat-model.md`](threat-model.md).
