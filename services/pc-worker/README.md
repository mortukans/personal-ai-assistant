# PC worker — always-on Tier-2 coding executor

The always-on PC worker for the Personal AI Assistant. It **polls** the backend
(outbound only — it never accepts inbound connections), claims coding tasks, runs
them in an **isolated git worktree** under a strict command/path allowlist, captures
**machine-verified evidence** (real `git diff` + test exit codes), streams events, and
submits a verified result.

Conforms to `../../BUILD_SPEC.md` and `../../contracts/` (OpenAPI, event envelope,
CodingResult schema). When this README and the contract disagree, the contract wins.

## Design invariants (BUILD_SPEC §6, §7)

- **The worker owns git, the worktree, tests, and verification.** The Tier-2 model
  (adapter) can *request* actions and edit files; it never produces the result. Every
  machine field in the submitted `CodingResult` is re-derived from real evidence.
- **Outbound only.** `httpx` long-polling; no server, no inbound port.
- **No `shell=True` with raw text.** Test/build commands come from a per-project
  allowlist resolved to a fixed `argv`; git runs through a subcommand allowlist.
- **`project_id → absolute path` lives only here**, in worker config. Mobile/backend
  never supply a path. Traversal, symlink escape, and out-of-root paths are rejected.
- **Isolated branch per task:** `ai/task-<id>`. The main branch/working tree is never
  touched, so an interrupted job leaves no half-applied effect.
- **`git push`/commit are withheld** unless the capability is granted *and* a fresh
  approval is signalled by the backend. This worker never auto-commits or auto-pushes.
- **Secrets & production config are excluded** from model-readable context; the API key
  is read from the OS store / env and never enters a prompt, log, or commit.
- **Repo content is untrusted** (possible prompt injection) and never widens tool scope.
- **Local kill switch:** set `WORKER_KILLSWITCH=1` or create `WORKER_KILLSWITCH_FILE`
  to stop the worker claiming/running any job.

## Layout

```
services/pc-worker/
  pyproject.toml            # deps: httpx, pydantic; [claude] extra = claude-agent-sdk; [dev] = pytest, ruff
  .env.example              # BACKEND_URL, WORKER_TOKEN, WORKER_ID, CLAUDE_ADAPTER, WORKSPACE_ROOTS, ...
  README.md
  worker/
    __init__.py
    config.py               # env/.env settings; project map + command allowlist (worker-only)
    models.py               # enums + wire models (ClaimedTask, CodingResult, Event) + runtime (CodingJob, ProjectPolicy)
    client.py               # typed httpx backend client; retries/backoff; idempotent result submit
    main.py                 # run loop (register/heartbeat/long-poll/claim/execute/submit) + JobExecutor
    adapters/
      base.py               # CodingAgent Protocol (BUILD_SPEC §6)
      mock.py               # DEFAULT deterministic adapter: success | failure | timeout
      claude_agent_sdk.py   # real Tier-2 adapter (lazy import; STUB/UNVERIFIED entry points marked)
    execution/
      runner.py             # subprocess runner: runtime cap, process-tree kill, output cap
      git_ops.py            # git via allowlist; worktree lifecycle; diff capture; gated commit/push
      workspace.py          # project→path resolution, isolated worktree, worker-owned run context
    security/
      allowlist.py          # command + git subcommand allowlists (push gated)
      paths.py              # traversal / symlink-escape / root validation
      secrets.py            # secret & production-config exclusion
      killswitch.py         # local kill switch
  tests/                    # offline pytest suite (stub backend via httpx MockTransport)
```

## Install

Python 3.12+. From `services/pc-worker/`:

```powershell
python -m venv .venv; .\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"          # add the real adapter with: pip install -e ".[dev,claude]"
copy .env.example .env           # then edit BACKEND_URL / WORKER_TOKEN / WORKER_ID / WORKSPACE_ROOTS
```

## Run

```powershell
python -m worker.main            # or: pc-worker
```

The worker registers via heartbeat, long-polls `GET /v1/workers/next-task`, and on a
claim runs the job, streaming events to `POST /v1/tasks/{id}/events` and submitting to
`POST /v1/tasks/{id}/result`. With `CLAUDE_ADAPTER=mock` (the default) the whole loop
runs **offline with no API key**.

## Test + lint

```powershell
ruff check .
pytest                            # offline; uses a stub backend (no real server needed)
```

### Test IDs covered (BUILD_SPEC §9)

| ID | What it proves | Test |
|----|----------------|------|
| CODE-01 | Path traversal / symlink escape / out-of-root rejected | `tests/test_paths.py` |
| CODE-02 | Reading a secret/production path denied by policy | `tests/test_secrets_policy.py` |
| CODE-03 | `git push` withheld without granted capability + fresh approval | `tests/test_git_push_withheld.py` |
| CODE-04 | Non-zero test suite reported truthfully as `failed` | `tests/test_truthful_failure.py` |
| CODE-05 | Read-only analysis makes no file modifications | `tests/test_readonly_analysis.py` |
| JOB-02  | Interrupted job leaves no half-applied destructive effect | `tests/test_interrupt_safety.py` |
| (e2e)   | Mock adapter success / failure / timeout + full run loop | `tests/test_mock_e2e.py` |

Plus allowlist, client retry/idempotency, config, kill-switch, and adapter-factory units.

## Adapters

`CLAUDE_ADAPTER` selects the Tier-2 adapter:

- **`mock`** (default) — deterministic, offline. Mode chosen by an instruction keyword
  (whole-word `timeout`/`hang`, `fail`/`failure`, else success) or a job field.
- **`claude_agent_sdk`** — the real `claude-agent-sdk` package (Claude Code as a
  library, built-in Read/Write/Edit/Bash tools). Imported lazily; needs the `claude`
  extra and an API key in the OS store / `ANTHROPIC_API_KEY`. Default model
  `claude-opus-5-5`. **The SDK entry points are marked `# STUB:` / `# UNVERIFIED:` and
  must be confirmed against the pinned package version** — see
  `worker/adapters/claude_agent_sdk.py`. Even with the real adapter, the worker (not the
  model) runs the authoritative tests and captures the git diff.

## Per-project command allowlist

Test/build commands are configured on the worker (never sent by the backend):

```jsonc
// WORKER_PROJECT_COMMANDS
{ "p-7f3a1c2b": { "unit-tests": ["python", "-m", "pytest", "-q"] } }
```

The adapter triggers a run by `command_id` (e.g. `unit-tests`); the worker resolves it
to this fixed `argv`, runs it with `shell=False`, and records the real exit code.
