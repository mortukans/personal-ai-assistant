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
  task gets a fresh branch; the branch outlives the attempt only when `git_commit` was
  granted and a worker-identity commit exists on it (see "Branches & artifacts").
- **The evidence reaches the phone.** Before the result is posted, the worker uploads
  the real patch (`kind=diff`, `patch.diff`, including untracked files) and one log per
  executed command (`kind=log`, `<command_id>.log`); `CodingResult.artifacts` holds the
  ids the backend returned, never placeholders.
- **Every job ends in `POST …/result`.** Workspace/git preparation failures are
  submitted as `failed` with the error; they never escape silently. A result the
  backend cannot take after retries is spooled to `WORKER_SPOOL_DIR` and re-submitted
  later under the same `Idempotency-Key`.
- **Stop signals.** While a job runs the worker polls task state and stops on
  `canceled`, `expired` **and `failed`** (e.g. a rejected approval), stops when the
  local kill switch is engaged, and cancels the job after
  `WORKER_HEARTBEAT_FAILURES_TO_CANCEL` consecutive heartbeat failures (the lease is
  presumed lost and the backend re-queues the task). The runtime cap
  (`max_runtime_seconds` from the claim) kills the child process tree; nothing leaks.
- **`git commit` only with the `git_commit` capability**, as `Assistant Worker
  <worker@local>` (identity set per command with `-c`, never in global/repo config),
  and `commit_created` is read back from git (`HEAD != base_head`), not assumed.
  **`git push` is never performed by the worker** (Phase 5).
- **Evidence over intent (BUILD_SPEC §12).** `HEAD` and every `refs/remotes/*` tip are
  snapshotted before and after the adapter runs. A commit without `git_commit`
  granted fails the task (`unauthorized commit`); any moved remote ref fails it
  (`unauthorized push`). `commit_created` and `pushed` come only from these snapshots.
- **`run_tests`/`run_build` are enforced in `Workspace.run_command`**; allowlisted
  executables are resolved to absolute paths at startup (bare `python` → the worker's
  own interpreter, `python -I`) and the worker refuses to start if one is missing.
- **Secrets & production config are excluded** from model-readable context. At startup
  the worker loads its settings and then scrubs every secret-hinted variable
  (`*TOKEN*`, `*SECRET*`, `*PASSWORD*`, `*PASSWD*`, `*API_KEY*`, `*APIKEY*`,
  `*CREDENTIAL*`, `*PRIVATE_KEY*`, `AWS_*`, `GH_*`, `GITHUB_*`, `ANTHROPIC*`) from its
  own environment, so no child process or the Claude CLI inherits them. The API key is
  handed to the SDK only via `ClaudeAgentOptions(env=...)` and never enters a prompt,
  log, event or commit.
- **Worktrees live under `WORKER_WORKTREE_DIR`** (default `var/worktrees/` under the
  worker, or `%LOCALAPPDATA%\assistant-worker\worktrees` when the checkout is so deep that
  Git for Windows would refuse the path), a directory the worker owns, never `%TEMP%`:
  the confinement root for the model.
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
    client.py               # typed httpx backend client; retries/backoff; idempotent result submit; artifact upload
    main.py                 # run loop (heartbeat/long-poll/claim/execute/upload/submit) + JobExecutor
    spool.py                # local result spool: undeliverable results re-submitted with the same key
    pair.py                 # `python -m worker.pair <challenge>` pairing CLI
    adapters/
      base.py               # CodingAgent Protocol (BUILD_SPEC §6)
      mock.py               # DEFAULT deterministic adapter: success | failure | timeout
      claude_agent_sdk.py   # real Tier-2 adapter (lazy import; confined via tools + PreToolUse hook)
    execution/
      runner.py             # subprocess runner: runtime cap, process-tree kill, output cap
      git_ops.py            # git via allowlist; worktree lifecycle; patch vs base_head; worker-identity commit
      workspace.py          # project→path resolution, isolated worktree, worker-owned run context
    security/
      allowlist.py          # command + git subcommand allowlists (push gated)
      paths.py              # traversal / symlink-escape / root validation
      secrets.py            # secret & production-config exclusion
      killswitch.py         # local kill switch
  tests/                    # offline pytest suite (stub backend via httpx MockTransport, fake claude_agent_sdk)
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

### Secrets in the OS credential store (`WORKER_SECRETS_BACKEND=keyring`)

```powershell
pip install -e ".[keyring]"                       # optional extra: keyring>=25 (imported lazily)
python -m worker.pair <challenge> --write-keyring --write-env .env
```

With `WORKER_SECRETS_BACKEND=keyring` the worker reads `WORKER_TOKEN` and
`ANTHROPIC_API_KEY` from the OS credential store (Windows Credential Manager, macOS
Keychain, Secret Service): service **`assistant-worker`**, username = the variable
name. Everything else still comes from env/`.env`. A value present in the store wins; a
missing entry falls back to env/`.env`. `--write-keyring` stores the token there; with
`--write-env` as well, `.env` receives only `WORKER_ID` and
`WORKER_SECRETS_BACKEND=keyring`. Store the API key with the package's own CLI:
`keyring set assistant-worker ANTHROPIC_API_KEY`. The Phase 4 environment scrub is
unchanged: after startup the values exist only in `Settings`. A missing package or
unusable backend is a clear startup error, never a silent fallback. `.env` stays the
default and documented path.

### Rotate the worker token

```powershell
python -m worker.rotate --write-env .env          # or: --write-keyring   (or both)
# python -m worker.rotate [--env PATH] [--backend URL] [--worker-id ID] --write-env PATH | --write-keyring
```

Reads the current credentials exactly like the worker (`.env` + environment, or the
credential store), calls `POST /v1/workers/{id}/token/rotate` with the current token and
stores the new one where asked. **The new token is never printed.** The backend keeps the
old token alive for a short grace period (60 s by default) and then kills it, so the CLI
refuses to run without a destination (exit 2). Exit 1 = the backend refused (a 401 means
the current token is already dead: re-pair); exit 3 = rotated but the new token could not
be stored (re-pair after the grace period). Restart the worker afterwards.

### Pause, resume, revoke (from the phone)

The heartbeat response carries `paused` (server kill switch, BUILD_SPEC §14). While paused
the worker keeps heartbeating and delivering spooled results but **never calls
`next-task`**; the change is logged once each way and the job already running finishes
normally. The loop also waits for its first heartbeat before the first claim, so a paused
or revoked worker never claims anything. A `401` on heartbeat or `next-task` (the PC was
removed, or the token was rotated past its grace) takes the heartbeat-failure path: the
running job is canceled (its result is spooled, since the token cannot deliver it), the
loop exits with the reason logged, and the process ends with exit code 3 instead of
spinning on a dead token.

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

### Branches & artifacts (BUILD_SPEC §11)

Each attempt runs on `ai/task-<id>-a<attempt>` in a throwaway worktree. When the job
ends (any status) the worker:

1. captures the patch against the attempt's base commit — `git add -A -N` (intent-to-add,
   so untracked files appear as `new file` hunks) then `git diff <base_head>` — and the
   changed-file list. Tool caches (`WORKER_DIFF_EXCLUDES`, default `.pytest_cache/`,
   `__pycache__/`, `*.pyc`, `.mypy_cache/`, `.ruff_cache/`, `node_modules/`,
   `.DS_Store`) are excluded via git pathspecs and never enter the patch;
2. with **`git_commit` granted** and something changed: `git add -A` + commit on the
   branch as `Assistant Worker <worker@local>`, message `ai: task <id> attempt <n>`
   (hooks and signing off). `commit_created` is then `HEAD != base_head`;
3. uploads `POST /v1/tasks/{id}/artifacts?kind=diff&name=patch.diff` whenever
   `files_changed` is non-empty, then `?kind=log&name=<command_id>.log` for every
   command it ran (header line with argv/exit code/duration, then the captured
   stdout+stderr; a repeated command id gets `-2`, `-3`, …). `CodingResult.artifacts`
   lists the returned ids, diff first. `task.diff.ready` (payload `{artifact_id, files}`)
   is emitted only once the diff is really fetchable;
4. if an upload still fails after the client's retries, the result is submitted without
   that artifact and `error` says so (`… not uploaded: …`) — an id is never invented;
5. posts the result, then removes the worktree. The branch is **kept only when a commit
   exists on it**; otherwise (edit_branch only, or nothing changed) it is deleted on every
   terminal status and the uploaded `patch.diff` is the retained edit — re-apply it with
   `git apply patch.diff`. Kept branches can be removed with `git branch -D ai/task-…`.

The worker never pushes (Phase 5). `pushed` is nevertheless evidence-based: it is
`true` only if a `refs/remotes/*` tip changed during the run — which also fails the
task as an unauthorized push.

### Result spool

If `POST …/result` fails after retries (backend down), the verified result and its
`Idempotency-Key` are written to `WORKER_SPOOL_DIR/<task_id>-a<attempt>.json`
(default `var/spool/` under `services/pc-worker/`, gitignored) and the worktree is
cleaned up only after that write. At startup and at the start of every loop iteration
the worker re-submits spooled results with the same key; the file is deleted on 2xx —
or on 404/409, which mean the task is gone or already finalized. A 409/404 on the first
submission is logged and not spooled.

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
| (art)   | Real patch (tracked edits + untracked files, `git apply --check`), log per command, real artifact ids, `task.diff.ready` payload, upload failure noted, `git_commit` retention | `tests/test_artifacts.py` |
| (spool) | Undeliverable result spooled and re-submitted with the same key; 404/409 drops | `tests/test_spool.py` |
| (cap)   | Runtime cap / `CancelledError` kills the child tree; no tests run after cancel | `tests/test_runner_cancel.py` |
| (pair)  | `worker.pair` CLI against the stub backend; token never printed | `tests/test_pair.py` |
| (p6)    | Paused worker heartbeats but never claims, logs once per change, resumes; revoked (401) worker stops cleanly without spinning, mid-job cancel + spooled result; `worker.rotate` writes/never prints the token, refuses without a destination, clear 401 message; keyring backend (fake module), scrub still applies, missing package is a clear error; tag-only mock mode | `tests/test_phase6_hardening.py` |
| (sdk)   | Real adapter against a fake `claude_agent_sdk`: exact `ClaudeAgentOptions`, hook decision table (allowlisted command allowed; `git push`, unlisted Bash, `..\..\.env`, absolute path outside the worktree, symlink escape, `WebFetch` without `network_access` denied), error `ResultMessage` → `failed` with no tests run, worker-requested interrupt → `canceled`, `interrupt()` before teardown, progress events | `tests/test_claude_sdk_adapter.py` |
| (guard) | Startup env scrub, absolute executables / refuse to start, `run_tests`/`run_build` enforced, worktree under `WORKER_WORKTREE_DIR`, caches excluded from the patch, unauthorized commit / push → `failed` | `tests/test_phase4_guards.py` |

Plus allowlist, client retry/idempotency/long-poll, config, kill-switch, and adapter-factory units.

## Adapters

`CLAUDE_ADAPTER` selects the Tier-2 adapter:

- **`mock`** (default) — deterministic, offline. With `WORKER_MOCK_MODE=auto` (default)
  the failure/timeout modes are selected **only** by an explicit tag at the start of the
  instruction: `[mock:failure] …` or `[mock:timeout] …` (case-insensitive; `scripts/e2e_demo.py`
  uses them). Plain words like "failing" or "hang" never change behaviour. Set
  `WORKER_MOCK_MODE=success|failure|timeout` to force one mode and ignore the
  instruction and its tag. After `cancel()` the mock never starts the test command.
- **`claude_agent_sdk`** — the real `claude-agent-sdk` package (Claude Code as a
  library), pinned `>=0.2.189,<0.3` and verified against the SDK reference
  (`ClaudeSDKClient`, `ClaudeAgentOptions`, `ResultMessage`, `PreToolUse` hooks).
  Imported lazily. Even with the real adapter, the worker (not the model) runs the
  authoritative tests and captures the git diff.

### Enabling the real adapter (BUILD_SPEC §12)

```powershell
pip install -e ".[dev,claude]"
# .env:
#   CLAUDE_ADAPTER=claude_agent_sdk
#   ANTHROPIC_API_KEY=sk-ant-...
#   CLAUDE_MODEL=claude-opus-5-5          # optional
#   WORKER_CLAUDE_MAX_TURNS=40            # optional
#   WORKER_CLAUDE_MAX_BUDGET_USD=2.0      # optional
```

**API key only.** A claude.ai subscription login is not a permitted way to run the SDK
here. The key is read from `.env`/the environment (dev; OS credential store later),
scrubbed from the process environment at startup, and handed to the SDK solely through
`ClaudeAgentOptions(env={"ANTHROPIC_API_KEY": ...})`. PyPI wheels bundle the Claude
Code binary; a source install (e.g. ARM64 Windows) needs the `claude` CLI on `PATH`
(or `cli_path`).

How a run is confined — the SDK is started with:

- `cwd` = the task's worktree; `setting_sources=[]` (no CLAUDE.md, settings, hooks or
  MCP servers from the repo or the user); `permission_mode="default"`;
  `system_prompt={"type": "preset", "preset": "claude_code", "append": <framing>}`
  where the framing holds only the instruction, the branch name and the allowlisted
  command ids — never a token or the project map;
- an explicit, restricting `tools=[...]`: `Read, Glob, Grep` always; `Edit, Write,
  MultiEdit, NotebookEdit` only with `edit_branch`/`format_code`; `Bash` only when the
  project has allowlisted commands **and** `run_tests`/`run_build` is granted;
  `WebFetch`/`WebSearch` only with `network_access`;
- `allowed_tools` (which pre-approves, never restricts) holds only scoped rules for
  the allowlisted commands, e.g. `Bash(python -m pytest -q *)` — nothing is
  pre-approved by bare tool name;
- `disallowed_tools`: `Bash(git push*)`, `Bash(git commit*)`, `Bash(git remote*)`,
  `Bash(curl *)`, `Bash(wget *)`, `Bash(Invoke-WebRequest *)`, `Bash(ssh *)`,
  `Bash(scp *)`, `Bash(rm -rf *)`, plus `Read(...)`/`Edit(...)` rules for `.env`,
  `.env.*`, `secrets/**`, `*.pem`, `*.key`, `*.p12`, `*.p8` (and `WebFetch`,
  `WebSearch` without `network_access`);
- `max_turns` / `max_budget_usd` from `WORKER_CLAUDE_MAX_TURNS` /
  `WORKER_CLAUDE_MAX_BUDGET_USD`; the task's runtime cap still applies;
- a **`PreToolUse` hook, the authority**, which allows or denies every tool call: a
  `Bash` command is allowed only if it has no shell operators and its argv (parsed with
  `shlex`) is prefixed by an allowlisted command's argv (`python -m pytest -q tests/x`
  matches `["python","-m","pytest","-q"]`); a `Read/Edit/Write/MultiEdit/NotebookEdit/
  Glob/Grep` path must resolve inside the worktree (symlinks resolved) and must not
  match the secret globs; any tool outside the explicit list is denied. Every decision
  is reported as a throttled `task.progress` event `{tool, path?, denied?, reason?}` —
  no file contents, no command output.

Truthful results: the `ResultMessage` is captured; `is_error` or `subtype !=
"success"` makes the task `failed` with `error = <subtype>` (e.g. `error_max_turns`)
and no allowlisted test is run. An interrupt the worker requested (cancel, kill
switch, runtime cap) ends as `canceled`. Cancel sends `interrupt()` while the client is
alive, then `disconnect()`, then a best-effort kill of the CLI process tree
(`taskkill /T /F` on the transport's pid when discoverable).

## Per-project command allowlist

Test/build commands are configured on the worker (never sent by the backend):

```jsonc
// WORKER_PROJECT_COMMANDS
{ "p-7f3a1c2b": { "unit-tests": ["python", "-m", "pytest", "-q"] } }
```

The adapter triggers a run by `command_id` (e.g. `unit-tests`); the worker resolves it
to this fixed `argv`, runs it with `shell=False`, and records the real exit code.
