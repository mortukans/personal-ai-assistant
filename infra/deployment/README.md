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

## Dev only

`infra/docker-compose.dev.yml` runs the backend on `localhost:8077`. It is not a production deployment (SQLite, no TLS).
