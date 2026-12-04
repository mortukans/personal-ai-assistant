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
- **Isolated branch per attempt:** `ai/task-<id>-a<attempt>`. The main branch/working
  tree is never touched, so an interrupted job leaves no half-applied effect. A retried
  task gets a fresh branch; a `failed`/`canceled` attempt deletes its branch, while a
  `completed` attempt keeps it (see "Branches" below).
- **Every job ends in `POST …/result`.** Workspace/git preparation failures are
  submitted as `failed` with the error; they never escape silently.
- **Stop signals.** While a job runs the worker polls task state and stops on
  `canceled`, `expired` **and `failed`** (e.g. a rejected approval), stops when the
  local kill switch is engaged, and cancels the job after
  `WORKER_HEARTBEAT_FAILURES_TO_CANCEL` consecutive heartbeat failures (the lease is
  presumed lost and the backend re-queues the task). The runtime cap
  (`max_runtime_seconds` from the claim) kills the child process tree; nothing leaks.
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
    pair.py                 # `python -m worker.pair <challenge>` pairing CLI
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
copy .env.example .env           # then edit BACKEND_URL / WORKSPACE_ROOTS / WORKER_PROJECTS
```

## Pair

The worker needs a `WORKER_ID` + `WORKER_TOKEN` issued by the backend. Get a pairing
challenge from the phone ("Pair a PC") or, on the backend host,
`python -m app.cli pair-code --worker`, then:

```powershell
python -m worker.pair <challenge> --write-env .env
# python -m worker.pair <challenge> [--backend URL] [--name NAME] [--write-env PATH] [--capabilities a,b]
```

The challenge is case-insensitive (stripped + lowercased before it is sent). The CLI
calls `POST /v1/workers/pair/finish`, prints `WORKER_ID=…`, and — only with
`--write-env` — appends/updates `WORKER_ID` and `WORKER_TOKEN` in that `.env` file.
**The token is never printed or logged.** `--backend` defaults to `BACKEND_URL` from the
environment / `.env`; `--name` defaults to the hostname.

## Run

```powershell
python -m worker.main            # or: pc-worker
```

The worker registers via heartbeat, long-polls `GET /v1/workers/next-task?wait=<s>`
(`WORKER_POLL_TIMEOUT_SECONDS`, server max 25; after a 204 it pauses
`WORKER_IDLE_PAUSE_SECONDS`, default 1 s), and on a claim runs the job, streaming
events to `POST /v1/tasks/{id}/events` and submitting to `POST /v1/tasks/{id}/result`.
`max_runtime_seconds` and `requires_review` come from the claim; the worker enforces the
cap and reports `review_required` from the flag. With `CLAUDE_ADAPTER=mock` (the
default) the whole loop runs **offline with no API key**.

### Branches

Each attempt runs on `ai/task-<id>-a<attempt>` in a throwaway worktree. On
`failed`/`canceled` the worktree **and the branch** are removed so a retry starts clean.
On `completed` the branch is kept (the diff is captured from the worktree index, not
committed, so the branch points at the base commit) — this is deliberately conservative
until Phase 3 adds artifact upload and a worker-identity commit; until then a kept
branch is the only trace a completed attempt leaves locally. Delete them with
`git branch -D ai/task-…` when you no longer want them.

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
| (stop)  | `failed`/`expired` stop states, kill switch mid-run, heartbeat-loss cancel, `requires_review` | `tests/test_stop_states.py` |
| (retry) | Branch per attempt, branch cleanup, prepare failure -> submitted `failed` | `tests/test_branch_per_attempt.py` |
| (cap)   | Runtime cap / `CancelledError` kills the child tree; no tests run after cancel | `tests/test_runner_cancel.py` |
| (pair)  | `worker.pair` CLI against the stub backend; token never printed | `tests/test_pair.py` |

Plus allowlist, client retry/idempotency/long-poll, config, kill-switch, and adapter-factory units.

## Adapters

`CLAUDE_ADAPTER` selects the Tier-2 adapter:

- **`mock`** (default) — deterministic, offline. With `WORKER_MOCK_MODE=auto` (default)
  the mode is chosen by an instruction keyword (whole-word `timeout`/`hang`,
  `fail`/`failure`, else success — `scripts/e2e_demo.py` relies on this). Set
  `WORKER_MOCK_MODE=success|failure|timeout` to force one mode and ignore the
  instruction. After `cancel()` the mock never starts the test command.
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
