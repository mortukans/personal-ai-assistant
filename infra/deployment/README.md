# Deployment variants

Blueprint-stage guidance. Nothing here has been run in production. Contract: [`BUILD_SPEC.md`](../../BUILD_SPEC.md).

## Non-negotiables (all variants)

- **Never forward a raw PC admin port to the internet** (RDP, SSH, a dev server, the worker itself). The PC is the highest-risk asset.
- **The worker is outbound-only.** It polls the backend over HTTPS (`GET /v1/workers/next-task`); it listens on nothing. See [ADR 0002](../../docs/adr/0002-worker-outbound-only.md).
- **Private HTTPS only** between clients and backend (valid TLS; no plaintext HTTP beyond `localhost` dev). Device and worker tokens are bearer credentials and must never cross plaintext.
- Secrets (provider API keys) live in the backend secret store or OS credential store, never in clients, images, or git.

## The three variants

| | A. Home-hosted | B. Small hosted backend + home PC worker | C. Tailscale-only |
|---|---|---|---|
| Backend runs on | Home machine/NAS | Small VPS / container host | Home machine, on tailnet |
| Worker runs on | Same home network | Home PC (outbound to backend) | Home PC, on tailnet |
| Phone/Watch reach backend via | Public hostname + port forward or tunnel | Public HTTPS hostname | Tailscale only |
| Public attack surface | Home network (highest) | One HTTPS endpoint | None |
| Watch off the phone/Wi-Fi | Works if reachable | Works over cellular/Wi-Fi | Needs Tailscale on the device: do not assume it works on the Watch |
| Ops burden | High (uptime, dyn-DNS, patching at home) | Low-medium | Low, but device setup is fiddly |
| Verdict | Avoid for a pilot | **Recommended for a robust pilot** | Good for a single-user dev setup |

### A. Home-hosted
Backend and worker both at home. Only viable with a tunnel or reverse proxy that terminates TLS; opening router ports to the backend puts your home network on the internet. Uptime depends on your ISP and power.

### B. Small hosted backend + home PC worker (recommended)
The backend is the only internet-facing component, on a small host with TLS. The home PC runs the worker, which dials out to the backend; no inbound path to the PC exists. Backend uptime is independent of the PC being on, so the phone/Watch can still queue tasks and see state while the PC is off (tasks wait in `queued`; see [runbooks](../../docs/runbooks.md)). Back up the SQLite DB and `var/blobs` ([backup guide](../backup/README.md)).

### C. Tailscale-only (the supported path for the current build)
Backend and worker reachable only over a tailnet. Smallest exposure. **Serve it over HTTPS** — the
apps ship no ATS exceptions, so a plain `http://` tailnet hostname is refused by iOS/watchOS:

```powershell
tailscale serve --bg 8077      # TLS for https://<pc-name>.<tailnet>.ts.net -> localhost:8077
```

(or `tailscale cert` + uvicorn `--ssl-certfile/--ssl-keyfile`). The full first-run sequence —
mint the first pairing code with `python -m app.cli pair-code`, pair the phone, mint codes for the
Watch and PC from the phone — is in [docs/FIRST_RUN.md](../../docs/FIRST_RUN.md). Keep
`ENABLE_DEV_ROUTES=false` (the default) on anything reachable from a network.

Caveat: the Watch is an independent app that networks directly; whether it can join your tailnet
(Tailscale has no watchOS client, so the Watch depends on the phone's Wi-Fi/VPN sharing) is
unverified. Do not choose C if Watch-without-phone use matters; verify on device first.

## Choosing

- Need Watch to work away from the phone, and want low risk: **B**.
- Single user, minimal exposure, verifying on your own devices now: **C** (above).
- Otherwise avoid **A**.

## Start on boot (Windows)

Both services run as **Scheduled Tasks** of the logged-in user (no third-party service
wrapper, BUILD_SPEC §14). The scripts in [`windows/`](windows/) use `Register-ScheduledTask`:
run at logon as the current user, restart on failure 3x (one minute apart), no execution
time limit, one instance at a time, working directory = the service directory (so `.env`,
the SQLite DB, `var/` and the OS credential store are found), stdout/stderr appended to
`services/<service>/var/logs/<backend|worker>.log`. Re-running an install script replaces
the task (idempotent). From PowerShell on the PC (no elevation needed):

```powershell
cd infra\deployment\windows
.\install-backend-task.ps1 [-RepoPath C:\code\assistant] [-PythonPath ...\python.exe] [-BindHost 127.0.0.1] [-Port 8077] [-StartNow]
.\install-worker-task.ps1  [-RepoPath C:\code\assistant] [-PythonPath ...\python.exe] [-StartNow]

Start-ScheduledTask -TaskName AssistantBackend      # or wait for the next logon
Start-ScheduledTask -TaskName AssistantWorker
Get-ScheduledTask -TaskName AssistantWorker | Get-ScheduledTaskInfo
Get-Content services\pc-worker\var\logs\worker.log -Tail 50 -Wait

.\uninstall-worker-task.ps1                         # stop + remove (logs are kept)
.\uninstall-backend-task.ps1
```

`-RepoPath` defaults to the checkout the scripts live in; `-PythonPath` defaults to the
service's `.venv\Scripts\python.exe` (else the first `python` on PATH). The backend binds
`127.0.0.1` by default: keep TLS in front of it (`tailscale serve --bg 8077`, variant C) and
never forward the plain port. The task only runs while that user is logged in (an "at logon"
trigger with an interactive logon type): set the PC to sign in automatically or use a locked
session; the credential store (`WORKER_SECRETS_BACKEND=keyring`) is per user, so register the
task as the same user that stored the secrets. Secrets stay in `.env` or the credential store;
nothing is written into the task definition. The scripts have been parse-checked, not yet
exercised on a production PC.

A worker whose token was **revoked** from the phone exits with code 3 after logging the
reason; the task restarts it three times and then leaves it stopped, which is the intended
end state (re-pair with `python -m worker.pair`). Pause/Resume from the phone never stops the
process: the worker keeps heartbeating and simply stops claiming.

## Dev only

`infra/docker-compose.dev.yml` runs the backend on `localhost:8077`. It is not a production deployment (SQLite, no TLS).
