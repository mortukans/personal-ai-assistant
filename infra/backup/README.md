# Backup and restore

State lives in two places (BUILD_SPEC section 5): the **SQLite database** (WAL mode) and the **blob store** `var/blobs/` (audio, diffs, logs; the DB holds only references). Back up both, taken as close together as possible.

## 1. SQLite database

Do not copy only the main `.sqlite` file while the app runs: in WAL mode recent commits may sit in the `-wal` file.

Preferred: the SQLite online backup, which is consistent while the backend runs.

```bash
sqlite3 var/app.db ".backup 'backup/app-$(date -u +%Y%m%dT%H%M%SZ).db'"
```

```powershell
sqlite3 var\app.db ".backup 'backup\app-$((Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')).db'"
```

Alternative (checkpoint, then copy): stop the backend or quiesce writes, then

```bash
sqlite3 var/app.db "PRAGMA wal_checkpoint(TRUNCATE);"
cp var/app.db backup/app.db     # -wal should now be empty/absent
```

If you copy a live DB file-wise, copy `-wal` and `-shm` with it. The DB filename above is an example; use the path from the backend settings.

## 2. Blob store

```bash
rsync -a --delete-after var/blobs/ backup/blobs/     # or robocopy on Windows
```

Blobs are content-addressed (`var/blobs/<hash>`), so they are append-mostly and cheap to sync incrementally. Orphans (blob without a DB row) are harmless; DB rows pointing to missing blobs are not, so take the DB backup **first**, then blobs.

## 3. Encryption at rest

Backups contain conversations, diffs, and possibly audio. Treat them as sensitive.

- Encrypt before leaving the machine (e.g. `age`, or an encrypted backup tool such as restic/borg). Keep the key off the same host and out of git.
- Encrypt the live volume too (BitLocker / FileVault / LUKS / provider disk encryption). The app does not currently encrypt the SQLite file itself.
- Integration tokens are stored as encrypted refs (`token_ref`), but provider API keys are in the secret store, which is **not** part of this backup: record where they are re-provisioned from.
- Retain a bounded history (e.g. daily 14, weekly 8) and respect conversation retention policies; old backups outlive deletions in the live DB.

## 4. Restore-test checklist

A backup that has never been restored is unverified. Run this at least before any pilot and after any schema change.

- [ ] Restore DB + blobs into a clean directory on a different machine/path (not over live data)
- [ ] `sqlite3 restored.db "PRAGMA integrity_check;"` returns `ok`
- [ ] `PRAGMA foreign_key_check;` returns nothing
- [ ] Start a backend against the restored data; `GET /health` is OK
- [ ] A known task's events replay in order (`GET /v1/tasks/{id}/events?after=0`), sequences monotonic
- [ ] A known diff/log artifact opens (blob hash matches `artifacts.content_hash`)
- [ ] Revoked devices/workers are still revoked (`revoked_at` preserved), so a restore cannot resurrect access
- [ ] Tasks that were `claimed`/`running` at backup time are handled via lease-expiry recovery, not blind re-execution (BUILD_SPEC section 4)
- [ ] Record the restore duration and the age of the backup used (your real RPO/RTO)
