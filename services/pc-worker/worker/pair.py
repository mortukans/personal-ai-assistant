"""Operator CLI: complete worker pairing.

    python -m worker.pair <challenge> [--backend URL] [--name NAME] [--write-env PATH]

The challenge comes from the owner's phone ("Pair a PC") or from the backend host's
``python -m app.cli pair-code --worker``. It is case-insensitive (BUILD_SPEC §10).
The CLI calls ``POST /v1/workers/pair/finish`` and prints ``WORKER_ID=…``. The worker
token is **never printed or logged**; it is only written to the ``.env`` file named by
``--write-env`` (``WORKER_ID``/``WORKER_TOKEN`` are appended or updated in place).
"""

from __future__ import annotations

import argparse
import asyncio
import os
import platform
import socket
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from worker.client import BackendClient, BackendError
from worker.config import load_dotenv
from worker.models import Capability

# What this worker can honour. git_push stays gated behind a fresh approval at runtime.
DEFAULT_CAPABILITIES: tuple[str, ...] = tuple(
    c.value for c in Capability if c is not Capability.NETWORK_ACCESS
)

_ENV_KEYS = ("WORKER_ID", "WORKER_TOKEN")


def _platform_name() -> str:
    system = platform.system().lower()
    return {"darwin": "macos"}.get(system, system or sys.platform)


def write_env(path: str | os.PathLike[str], worker_id: str, worker_token: str) -> None:
    """Append or update ``WORKER_ID``/``WORKER_TOKEN`` in a ``.env`` file.

    Every other line is preserved byte-for-byte. The file is created if missing.
    """
    p = Path(path)
    lines: list[str] = []
    if p.is_file():
        lines = p.read_text(encoding="utf-8").splitlines()
    values = {"WORKER_ID": worker_id, "WORKER_TOKEN": worker_token}
    seen: set[str] = set()
    out: list[str] = []
    for raw in lines:
        stripped = raw.strip()
        key = stripped[len("export ") :] if stripped.startswith("export ") else stripped
        key = key.partition("=")[0].strip()
        if key in values and not stripped.startswith("#"):
            if key not in seen:
                out.append(f"{key}={values[key]}")
                seen.add(key)
            continue  # drop duplicates
        out.append(raw)
    for key in _ENV_KEYS:
        if key not in seen:
            out.append(f"{key}={values[key]}")
    p.write_text("\n".join(out) + "\n", encoding="utf-8")
    try:
        os.chmod(p, 0o600)  # best effort; no-op semantics on Windows
    except OSError:
        pass


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m worker.pair",
        description="Complete PC worker pairing with the backend (prints WORKER_ID; "
        "the token is only ever written to --write-env).",
    )
    parser.add_argument("challenge", help="worker pairing challenge (case-insensitive)")
    parser.add_argument(
        "--backend",
        default=None,
        help="backend base URL (default: BACKEND_URL from the environment / .env, "
        "else http://localhost:8077)",
    )
    parser.add_argument(
        "--name", default=None, help="worker display name (default: this machine's hostname)"
    )
    parser.add_argument(
        "--write-env",
        default=None,
        metavar="PATH",
        help="append/update WORKER_ID and WORKER_TOKEN in this .env file",
    )
    parser.add_argument(
        "--capabilities",
        default=",".join(DEFAULT_CAPABILITIES),
        help="comma-separated capabilities to advertise (default: %(default)s)",
    )
    return parser


async def pair(
    challenge: str,
    backend_url: str,
    name: str,
    capabilities: Sequence[str],
    *,
    client_factory: Callable[[str], BackendClient] | None = None,
) -> tuple[str, str]:
    """Finish pairing; returns ``(worker_id, worker_token)``."""
    normalized = challenge.strip().lower()
    if not normalized:
        raise ValueError("empty pairing challenge")
    client = (
        client_factory(backend_url)
        if client_factory is not None
        else BackendClient(backend_url, worker_token="")
    )
    try:
        data = await client.pair_finish(normalized, name, _platform_name(), list(capabilities))
    finally:
        await client.aclose()
    worker_id = str(data.get("worker_id") or "")
    worker_token = str(data.get("worker_token") or "")
    if not worker_id or not worker_token:
        raise BackendError(200, "pair/finish response is missing worker_id/worker_token")
    return worker_id, worker_token


def main(
    argv: Sequence[str] | None = None,
    *,
    client_factory: Callable[[str], BackendClient] | None = None,
    environ: dict[str, str] | None = None,
) -> int:
    args = build_parser().parse_args(argv)
    env = dict(load_dotenv(args.write_env or ".env"))
    env.update(environ if environ is not None else os.environ)
    backend_url = (args.backend or env.get("BACKEND_URL") or "http://localhost:8077").rstrip("/")
    name = args.name or socket.gethostname() or "pc-worker"
    caps = [c.strip() for c in args.capabilities.split(",") if c.strip()]

    try:
        worker_id, worker_token = asyncio.run(
            pair(args.challenge, backend_url, name, caps, client_factory=client_factory)
        )
    except BackendError as exc:
        print(f"pairing failed: {exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"pairing failed: {exc}", file=sys.stderr)
        return 2

    print(f"WORKER_ID={worker_id}")
    if args.write_env:
        write_env(args.write_env, worker_id, worker_token)
        print(f"wrote WORKER_ID and WORKER_TOKEN to {args.write_env}")
    else:
        print(
            "worker token received (not shown). Re-run with --write-env .env to store it, "
            "or pair again.",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
