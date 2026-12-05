# First run — from a fresh backend to a paired iPhone, Watch and PC

This is the supported path after Phase 1 of the fix plan. It assumes the backend runs on your
always-on PC and the devices reach it over **Tailscale with HTTPS** (no ATS exceptions are shipped
in the apps, so plain `http://` to a tailnet hostname will be refused by iOS/watchOS).

## 0. Expose the backend over HTTPS (once)

On the PC (Tailscale installed and logged in, MagicDNS + HTTPS certificates enabled in the admin
console):

```powershell
tailscale serve --bg 8077
```

That terminates TLS with a publicly trusted certificate for `https://<pc-name>.<tailnet>.ts.net`
and forwards to the backend on `localhost:8077`. Start the backend with `python -m app --host 0.0.0.0 --port 8077`
(from `services/backend`; the launcher picks the Windows-safe event loop — bare `uvicorn` stops accepting
connections on Windows after a client drops mid-connect). (Alternative: `tailscale cert` and run uvicorn
with `--ssl-certfile/--ssl-keyfile`.) Verify from any tailnet device: `https://<pc-name>.<tailnet>.ts.net/health`.

Keep `ENABLE_DEV_ROUTES=false` (the default). The dev bootstrap route must never be exposed on a
network.

## 1. Mint the first pairing code (backend host)

```powershell
cd services/backend
python -m app.cli pair-code
```

Prints a lowercase `xxxx-xxxx-xxxx` code valid for a few minutes. It creates (or reuses) the single
owner user. Codes are case-insensitive.

## 2. Pair the iPhone

Install from TestFlight → on the first screen enter the backend URL
(`https://<pc-name>.<tailnet>.ts.net`) → tap **Start pairing** → type the code from step 1.

## 3. Pair the Watch (from the phone)

iPhone → **Connections → Pair another device** → it shows a code. On the Watch, enter the same
backend URL, then the code. The watch gets its **own** session (it works without the phone).

## 4. Pair the PC worker (from the phone)

iPhone → **Connections → Pair a PC** → it shows a challenge. On the PC:

```powershell
cd services/pc-worker
python -m worker.pair <challenge> --backend https://<pc-name>.<tailnet>.ts.net --write-env .env   # same PC as the backend: use http://127.0.0.1:8077
python -m worker.main
```

`--write-env` stores `WORKER_ID`/`WORKER_TOKEN` in `.env`; the token is never printed. Set
`WORKSPACE_ROOTS` and `WORKER_PROJECTS` in `.env` for the repos the worker may touch.

### Keep the token out of `.env` (OS credential store, optional)

```powershell
pip install -e ".[keyring]"
python -m worker.pair <challenge> --backend https://... --write-keyring --write-env .env
```

`--write-keyring` puts `WORKER_TOKEN` into the Windows Credential Manager / macOS Keychain
(service `assistant-worker`, username `WORKER_TOKEN`); with `--write-env` too, `.env` only gets
`WORKER_ID` and `WORKER_SECRETS_BACKEND=keyring`. `ANTHROPIC_API_KEY` can live there as well:
`keyring set assistant-worker ANTHROPIC_API_KEY` (the `keyring` package's CLI prompts for it).
Rotate the worker token later with `python -m worker.rotate --write-keyring` (or `--write-env
.env`), then restart the worker. Pause/Resume/Remove a PC from the phone's Connections screen.

### Start on boot (Windows)

Once the worker runs by hand, register it (and the backend, if it is on the same PC) as
Scheduled Tasks that start at logon and restart on failure:

```powershell
cd infra\deployment\windows
.\install-backend-task.ps1 -StartNow
.\install-worker-task.ps1 -StartNow
```

Details, parameters and the uninstall scripts: [infra/deployment/README.md](../infra/deployment/README.md#start-on-boot-windows).

## If a code was lost or expired

Run `python -m app.cli pair-code` again (or `--worker` for a PC challenge). Devices can be listed
and revoked with `python -m app.cli list-devices` / `revoke-device <id>`, or from the phone's
Connections screen.

## Enabling real Claude on the PC (Phase 4)

Until this is done the worker runs the deterministic **mock** adapter (no credentials, trivial edits).
To let the worker run real coding tasks with Claude, on the PC:

```powershell
cd services/pc-worker
pip install -e ".[claude]"        # installs claude-agent-sdk (pinned >=0.2.189,<0.3; the wheel bundles the Claude Code CLI)
```

Then in `services/pc-worker/.env` set:

```
CLAUDE_ADAPTER=claude_agent_sdk
ANTHROPIC_API_KEY=sk-ant-...      # an Anthropic Console API key. A claude.ai subscription login is NOT a permitted way to run the SDK.
```

and restart the worker (`python -m worker.main`). What Claude may do is governed by `BUILD_SPEC.md` §12: it works only inside the task's
worktree, can run only the project's allowlisted commands, cannot push, commit (unless `git_commit` is granted), reach the network
(unless `network_access` is granted) or read secret files, never sees the worker's tokens, and every tool use shows up on the phone's
task timeline. Spend is capped per task (`WORKER_CLAUDE_MAX_TURNS`, `WORKER_CLAUDE_MAX_BUDGET_USD`) on top of the runtime cap.

Start with the disposable demo repo and a small instruction; point `WORKER_PROJECTS` at a real repo only once you have watched a
few runs. Never give the worker a repository that contains production secrets.
