"""Local result spool (BUILD_SPEC §11, "Result delivery").

If ``POST /v1/tasks/{id}/result`` still fails after the client's retries, the verified
result is written to ``<spool_dir>/<task_id>-a<attempt>.json`` together with the
``Idempotency-Key`` it was submitted under. The run loop re-submits spooled results
(same key, so a late-arriving earlier attempt can never double-record) at startup and
at the start of every iteration, deleting the file on 2xx — or on 404/409, which mean
the task is gone or already finalized and the spooled copy can never land.

The worktree is torn down only after a 2xx or a successful spool write, so a result
is never lost between "verified" and "delivered".
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from worker.client import BackendClient, BackendError
from worker.models import CodingResult

log = logging.getLogger("pc_worker.spool")

# Statuses that mean the backend will never accept this result: drop the file.
_DROP_STATUSES = frozenset({404, 409})

_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


def _safe_name(value: str) -> str:
    return _SAFE.sub("_", value).strip("_") or "task"


@dataclass(slots=True, frozen=True)
class SpoolEntry:
    path: Path
    task_id: str
    attempt: int
    idempotency_key: str
    result: CodingResult
    spooled_at: str


class ResultSpool:
    """Durable, file-per-result spool. Writes are atomic (tmp + replace)."""

    def __init__(self, directory: str | os.PathLike[str]) -> None:
        self.directory = Path(directory)

    def path_for(self, task_id: str, attempt: int) -> Path:
        return self.directory / f"{_safe_name(task_id)}-a{max(int(attempt), 1)}.json"

    def write(
        self, task_id: str, attempt: int, result: CodingResult, idempotency_key: str
    ) -> Path:
        self.directory.mkdir(parents=True, exist_ok=True)
        target = self.path_for(task_id, attempt)
        payload = {
            "task_id": task_id,
            "attempt": int(attempt),
            "idempotency_key": idempotency_key,
            "spooled_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "result": result.model_dump(mode="json"),
        }
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(tmp, target)
        return target

    def entries(self) -> list[SpoolEntry]:
        """All spooled results, oldest first. Unreadable files are skipped (and logged)."""
        if not self.directory.is_dir():
            return []
        out: list[SpoolEntry] = []
        for path in sorted(self.directory.glob("*.json"), key=lambda p: p.stat().st_mtime):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                out.append(
                    SpoolEntry(
                        path=path,
                        task_id=str(data["task_id"]),
                        attempt=int(data.get("attempt", 1)),
                        idempotency_key=str(data["idempotency_key"]),
                        result=CodingResult.model_validate(data["result"]),
                        spooled_at=str(data.get("spooled_at", "")),
                    )
                )
            except (OSError, ValueError, KeyError) as exc:
                log.error("ignoring unreadable spool file %s: %s", path, exc)
        return out

    def delete(self, path: Path) -> None:
        try:
            path.unlink()
        except FileNotFoundError:
            pass


async def resubmit_spooled(spool: ResultSpool, client: BackendClient) -> int:
    """Re-submit every spooled result with its original key. Returns how many were cleared."""
    cleared = 0
    for entry in spool.entries():
        try:
            await client.submit_result(
                entry.task_id, entry.result, idempotency_key=entry.idempotency_key
            )
        except BackendError as exc:
            if exc.status in _DROP_STATUSES:
                log.warning(
                    "dropping spooled result for task %s attempt %d: backend says %d",
                    entry.task_id,
                    entry.attempt,
                    exc.status,
                )
            else:
                log.warning(
                    "spooled result for task %s attempt %d still undeliverable: %s",
                    entry.task_id,
                    entry.attempt,
                    exc,
                )
                continue
        else:
            log.info("delivered spooled result for task %s attempt %d", entry.task_id, entry.attempt)
        spool.delete(entry.path)
        cleared += 1
    return cleared
