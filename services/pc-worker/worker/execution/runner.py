"""Subprocess runner.

Runs an already-validated ``argv`` (never ``shell=True``) in a given cwd with:
  * a hard runtime cap (the child process *tree* is killed on timeout/cancel),
  * a captured output cap (``max_log_bytes``),
  * a stable exit code for the caller to turn into verified evidence.

On POSIX the child is started in its own process group so the whole tree is killed;
on Windows a Job-less best-effort kill via ``taskkill /T`` is used, falling back to
``Process.kill``.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass


@dataclass(slots=True)
class RunResult:
    command_id: str
    argv: list[str]
    exit_code: int
    duration_seconds: float
    output: str  # combined stdout+stderr, truncated to the cap
    timed_out: bool = False
    canceled: bool = False

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out and not self.canceled


class CommandRunner:
    def __init__(self, max_log_bytes: int = 1_048_576) -> None:
        self.max_log_bytes = max_log_bytes

    async def run(
        self,
        command_id: str,
        argv: list[str],
        cwd: str,
        *,
        timeout_seconds: float,
        env: dict[str, str] | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> RunResult:
        """Run ``argv`` in ``cwd``; enforce timeout, process-tree kill, and output cap."""
        start = time.monotonic()
        creationflags = 0
        preexec_fn = None
        if os.name == "posix":
            preexec_fn = os.setsid  # new session/process group
        else:
            creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=cwd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=env,
            creationflags=creationflags,
            preexec_fn=preexec_fn,
        )

        timed_out = False
        canceled = False

        async def _watch_cancel() -> None:
            # Resolve as soon as cancellation is requested.
            if cancel_event is not None:
                await cancel_event.wait()

        comm = asyncio.ensure_future(proc.communicate())
        waiters = [comm]
        cancel_task: asyncio.Task | None = None
        if cancel_event is not None:
            cancel_task = asyncio.ensure_future(_watch_cancel())
            waiters.append(cancel_task)

        try:
            done, _pending = await asyncio.wait(
                waiters, timeout=timeout_seconds, return_when=asyncio.FIRST_COMPLETED
            )
            if comm not in done:
                # Either timed out or cancel fired first.
                canceled = cancel_task is not None and cancel_task in done
                timed_out = not canceled
                self._kill_tree(proc)
                try:
                    await asyncio.wait_for(comm, timeout=5)
                except (TimeoutError, ProcessLookupError):
                    pass
        except asyncio.CancelledError:
            # The awaiting task was cancelled (e.g. the orchestrator's runtime cap
            # fired via ``asyncio.wait_for``). Never leak the child: kill the whole
            # tree, reap it, then propagate the cancellation.
            self._kill_tree(proc)
            comm.cancel()
            with contextlib.suppress(Exception, asyncio.CancelledError):
                await asyncio.wait_for(proc.wait(), timeout=5)
            raise
        finally:
            if cancel_task is not None and not cancel_task.done():
                cancel_task.cancel()

        stdout_bytes = b""
        if comm.done() and not comm.cancelled():
            try:
                out, _ = comm.result()
                stdout_bytes = out or b""
            except Exception:  # noqa: BLE001 - defensive; report what we can
                stdout_bytes = b""

        output = stdout_bytes[: self.max_log_bytes].decode("utf-8", errors="replace")
        if len(stdout_bytes) > self.max_log_bytes:
            output += "\n...[output truncated]..."

        exit_code = proc.returncode if proc.returncode is not None else -1
        if timed_out and exit_code == 0:
            exit_code = -1
        return RunResult(
            command_id=command_id,
            argv=list(argv),
            exit_code=exit_code,
            duration_seconds=time.monotonic() - start,
            output=output,
            timed_out=timed_out,
            canceled=canceled,
        )

    @staticmethod
    def _kill_tree(proc: asyncio.subprocess.Process) -> None:
        pid = proc.pid
        if pid is None:
            return
        try:
            if os.name == "posix":
                os.killpg(os.getpgid(pid), signal.SIGKILL)
            else:
                # Best-effort tree kill on Windows.
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )
        except (ProcessLookupError, PermissionError, OSError):
            pass
        try:
            proc.kill()
        except (ProcessLookupError, OSError):
            pass


def python_argv(*args: str) -> list[str]:
    """Helper: an isolated-interpreter python command (``python -I``) for allowlists."""
    return [sys.executable, "-I", *args]
