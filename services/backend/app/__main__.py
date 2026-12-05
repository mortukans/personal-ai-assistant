"""``python -m app`` — the supported way to run the backend.

Why not plain ``uvicorn app.main:app``: on Windows, asyncio's default Proactor event
loop stops accepting connections for good once a client drops mid-accept
("Accept failed on a socket: [WinError 64]"); the process stays alive, existing
keep-alive connections keep working, and every new connection is refused. This
was observed in production use with a phone on Wi-Fi. The selector loop does not
have that failure mode, so this launcher selects it on Windows before uvicorn
starts. On other platforms it is a thin wrapper around ``uvicorn.run``.
"""

from __future__ import annotations

import argparse
import asyncio
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app", description="Run the backend.")
    parser.add_argument("--host", default="127.0.0.1", help="bind address (0.0.0.0 for the LAN)")
    parser.add_argument("--port", type=int, default=8077)
    parser.add_argument("--reload", action="store_true", help="dev auto-reload")
    parser.add_argument("--log-level", default="info")
    args = parser.parse_args(argv)

    if sys.platform == "win32":
        # Must happen before uvicorn creates its loop.
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    import uvicorn  # noqa: PLC0415 - after the policy is set

    uvicorn.run(
        "app.main:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        log_level=args.log_level,
        loop="asyncio",
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
