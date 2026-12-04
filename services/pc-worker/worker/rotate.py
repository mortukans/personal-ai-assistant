"""Operator CLI: rotate the worker token (BUILD_SPEC §14).

    python -m worker.rotate --write-env .env
    python -m worker.rotate --write-keyring            # WORKER_SECRETS_BACKEND=keyring setups
    python -m worker.rotate [--env PATH] [--backend URL] [--worker-id ID] ...

Reads the CURRENT ``WORKER_ID``/``WORKER_TOKEN`` exactly like the worker does (``.env``
+ environment, or the OS credential store with ``WORKER_SECRETS_BACKEND=keyring``), calls
``POST /v1/workers/{id}/token/rotate`` with it and stores the NEW token where asked.
The backend keeps the old token alive for a short grace period (default 60 s) and then
kills it, so a destination is mandatory: the CLI refuses to rotate without
``--write-env`` or ``--write-keyring``. The token is **never printed or logged**.
Restart the running worker afterwards; it still holds the old token in memory.

Exit codes: 0 ok; 1 the backend refused (401 = the current token is already dead:
re-pair); 2 bad usage / no current credentials; 3 rotated but the new token could not
be stored (re-pair: the old token dies after the grace period).
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from collections.abc import Callable, Sequence

from worker.client import BackendClient, BackendError
from worker.config import load_settings
from worker.pair import store_token
from worker.security.keyring_store import KeyringUnavailable


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m worker.rotate",
        description="Rotate this worker's token with the backend and store the new one "
        "(never printed). The old token dies after the backend's grace period.",
    )
    parser.add_argument(
        "--env",
        default=".env",
        metavar="PATH",
        help="the .env to read the current WORKER_ID/WORKER_TOKEN/BACKEND_URL from "
        "(default: .env; the process environment wins over it)",
    )
    parser.add_argument("--backend", default=None, help="backend base URL (default: BACKEND_URL)")
    parser.add_argument("--worker-id", default=None, help="worker id (default: WORKER_ID)")
    parser.add_argument(
        "--write-env",
        default=None,
        metavar="PATH",
        help="rewrite WORKER_TOKEN (and WORKER_ID) in this .env file",
    )
    parser.add_argument(
        "--write-keyring",
        action="store_true",
        help="store the new WORKER_TOKEN in the OS credential store (service assistant-worker)",
    )
    return parser


async def rotate(
    backend_url: str,
    worker_id: str,
    current_token: str,
    *,
    client_factory: Callable[[str, str], BackendClient] | None = None,
) -> tuple[str, str]:
    """Call the rotate endpoint; returns ``(worker_id, new_token)``."""
    client = (
        client_factory(backend_url, current_token)
        if client_factory is not None
        else BackendClient(backend_url, current_token)
    )
    try:
        data = await client.rotate_token(worker_id)
    finally:
        await client.aclose()
    new_id = str(data.get("worker_id") or worker_id)
    new_token = str(data.get("worker_token") or "")
    if not new_token:
        raise BackendError(200, "token/rotate response is missing worker_token")
    if new_id != worker_id:
        raise BackendError(200, "token/rotate response is for a different worker_id")
    return new_id, new_token


def main(
    argv: Sequence[str] | None = None,
    *,
    client_factory: Callable[[str, str], BackendClient] | None = None,
    environ: dict[str, str] | None = None,
) -> int:
    args = build_parser().parse_args(argv)
    if not (args.write_env or args.write_keyring):
        print(
            "rotation refused: the old token dies after the grace period, so the new one "
            "must be stored; pass --write-env PATH and/or --write-keyring",
            file=sys.stderr,
        )
        return 2
    try:
        settings = load_settings(
            environ=environ if environ is not None else dict(os.environ), dotenv_path=args.env
        )
    except KeyringUnavailable as exc:
        print(f"rotation failed: {exc}", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(f"rotation failed: {exc}", file=sys.stderr)
        return 2
    backend_url = (args.backend or settings.backend_url).rstrip("/")
    worker_id = args.worker_id or settings.worker_id
    if not worker_id or not settings.worker_token:
        print(
            "rotation failed: no current WORKER_ID/WORKER_TOKEN found (checked "
            f"{args.env}, the environment"
            f"{' and the OS credential store' if settings.secrets_backend == 'keyring' else ''}); "
            "pair first with python -m worker.pair",
            file=sys.stderr,
        )
        return 2

    try:
        worker_id, new_token = asyncio.run(
            rotate(backend_url, worker_id, settings.worker_token, client_factory=client_factory)
        )
    except BackendError as exc:
        hint = " (the current token is no longer valid: re-pair)" if exc.unauthorized else ""
        print(f"rotation failed: {exc}{hint}", file=sys.stderr)
        return 1

    try:
        notes = store_token(
            worker_id, new_token, write_env_path=args.write_env, write_keyring=args.write_keyring
        )
    except (KeyringUnavailable, OSError) as exc:
        print(
            f"rotated, but the new token could not be stored: {exc}. The old token dies "
            "after the backend's grace period; re-pair with python -m worker.pair.",
            file=sys.stderr,
        )
        return 3
    print(f"WORKER_ID={worker_id}")
    for note in notes:
        print(note)
    print("rotated; restart the worker so it picks up the new token.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
