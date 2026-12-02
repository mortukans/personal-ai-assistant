"""Local kill switch.

An operator can stop the worker from claiming or running any job without touching
the backend: set ``WORKER_KILLSWITCH=1`` in the environment, or create the file named
by ``WORKER_KILLSWITCH_FILE``. The worker checks this before claiming and again
before executing each job (fail closed).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

_TRUE = {"1", "true", "yes", "on"}


@dataclass(slots=True)
class KillSwitch:
    file_path: str = ""
    env_var: str = "WORKER_KILLSWITCH"

    def engaged(self, environ: dict[str, str] | None = None) -> bool:
        env = environ if environ is not None else os.environ
        if env.get(self.env_var, "").strip().lower() in _TRUE:
            return True
        if self.file_path and Path(self.file_path).exists():
            return True
        return False

    def reason(self) -> str:
        return (
            f"kill switch engaged (env {self.env_var} or file {self.file_path!r}); "
            "worker will not claim or run jobs"
        )
