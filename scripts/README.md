# scripts/

Dev helpers. Primary target is Windows PowerShell; `.sh` equivalents are for macOS/Linux/Git Bash. Each creates a per-package `.venv`, installs `-e ".[dev]"`, and copies `.env.example` to a git-ignored `.env` if none exists.

| Task | PowerShell | Bash |
|---|---|---|
| Run backend (uvicorn, port 8077, reload) | `.\scripts\dev-backend.ps1` | `scripts/dev-backend.sh` |
| Run worker (mock adapter) | `.\scripts\dev-worker.ps1` | `scripts/dev-worker.sh` |
| ruff + pytest for both packages | `.\scripts\run-tests.ps1` | `scripts/run-tests.sh` |

Options: `-Port`, `-NoReload`, `-SkipInstall` (backend); `-Adapter mock|claude_agent_sdk`, `-SkipInstall` (worker); `-SkipInstall` (tests). Bash uses `PORT=`, `--no-reload`, `--adapter`, `--skip-install`.

If PowerShell blocks the scripts: `powershell -ExecutionPolicy Bypass -File scripts\dev-backend.ps1`.

Notes
- Run the backend first, pair the worker (see `docs/runbooks.md`), put `WORKER_TOKEN` in `services/pc-worker/.env`, then start the worker. The worker is outbound-only.
- The real adapter needs `ANTHROPIC_API_KEY` in your environment or OS credential store. Never put it in `.env.example` or git.
- `run-tests` mirrors `.github/workflows/ci.yml`. Apple targets are built on a Mac in Xcode, not here.
- These scripts were written against the layout in `BUILD_SPEC.md` (`app.main:app`, `python -m worker.main`); adjust if the components change those entry points.
