# Release checklist (TestFlight / Apple)

State as of Phase 6 (2026-12-04). A ticked box means it is done and verifiable in this repo today; an unticked box is still to do or must be verified on hardware. Nothing here claims a build has passed Beta App Review.

## Backend and worker (verifiable in the repo)

- [x] Backend suite green: `cd services/backend && ruff check . && pytest -q -o addopts=""` (Phase 6: 121 tests).
- [x] Contracts valid: `openapi.yaml` passes `openapi-spec-validator` (OpenAPI 3.1, no `nullable`); every fixture validates against its JSON schema (`tests/test_contracts.py`).
- [x] Providers default to mocks; real providers opt-in via env; keys never committed (`.env` is git-ignored, `.env.example` has blanks).
- [x] Dev bootstrap route off by default (`ENABLE_DEV_ROUTES=false`); first run uses `python -m app.cli pair-code`.
- [x] Session hardening: refresh expiry, reuse detection, worker rotate/revoke/pause, rate limits (see [`threat-model.md`](threat-model.md)).
- [x] Voice clips not stored by default; `AUDIO_MAX_BYTES` and content-type allowlist enforced.
- [x] Silent push path with a mock provider; APNs provider implemented behind the `push` extra.
- [x] Export / delete-me routes.
- [ ] APNs verified end-to-end on a device (needs `APNS_*` from the developer account; **not done**).
- [ ] Backend reachable over HTTPS (Tailscale `serve` / `cert`) from the phone **off Wi-Fi**; `BACKEND_URL` set in the apps before pairing.
- [ ] Windows start-on-boot scripts registered on the PC (`infra/deployment/windows/`), backend and worker restart after a reboot.
- [ ] Backup/restore rehearsed ([`infra/backup`](../infra/backup/README.md)).
- [ ] Worker suite green and `scripts/e2e_demo.py` green in CI.

## Platform targets

- [ ] Watch hardware: Apple Watch SE 2nd gen (2022); last supported OS is **watchOS 26**. Do not use watchOS 27 APIs.
- [ ] watchOS deployment target 10.0 (11.0 acceptable); not 26.
- [ ] iOS deployment target 17.0 (18.0 acceptable).
- [ ] Watch target "Supports Running Without iOS App Installation" enabled; verify `WKRunsIndependentlyOfCompanionApp`.
- [ ] Watch networks directly with `URLSession`; WatchConnectivity is opportunistic only (queued snapshot before activation — Phase 6).

## Security and secrets (Apple side)

- [ ] No hardcoded keys in source, plists, scheme env vars or assets (grep the repo and the archive). Provider keys are server-side only.
- [ ] Device credentials in the Keychain only; the P-256 private key in `lv.assistant.device-key`, this-device-only, never synced.
- [ ] Production backend URL is HTTPS; no ATS exceptions ship.
- [ ] No secrets in logs or crash reports.
- [ ] Apps send a real P-256 public key at pairing (build 15 sent 32 random bytes and is rejected with 422 by a Phase 6 backend).

## Privacy strings and permissions

- [ ] `NSMicrophoneUsageDescription` in the iOS target and in the watch app target's Info.plist (verify on device).
- [ ] Notification permission is **not** required for silent pushes; if a visible notification is ever added, add the purpose string.
- [ ] App Privacy details match the real flows: audio uploaded to the backend and (when configured) to STT/TTS providers; audio not retained by default; `GET /v1/me/export` and `DELETE /v1/me` back the "export"/"delete my data" settings.
- [ ] Privacy policy URL ready (required for external TestFlight).

## Build and distribution

- [ ] Signing and bundle IDs configured for iOS app, watch app and any extensions; `APNS_TOPIC` equals the iOS bundle id (watch topic is `<bundle>.watchkitapp`).
- [ ] Version/build numbers incremented; archive uploaded via Xcode/Transporter.
- [ ] Builds expire after 90 days: calendar a re-upload.
- [ ] Internal testing: up to 100 testers, no Beta App Review. External: up to 10,000; first build of each version needs Beta App Review; test notes and a pairing path supplied.
- [ ] Watch app installing alongside the iOS app is expected but not guaranteed (verify; do not promise).

## Device verification

- [ ] Apple Watch SE 2nd gen smoke test, phone away: launch, pair, record, Confirm/Retry transcript, receive an answer, Run a proposed task, approve a push.
- [ ] iPhone smoke test: pair, create task, diff review, approve/reject, pause/resume/remove a worker, revoke a device, export data, delete all data (signs out).
- [ ] Silent push observed on both platforms at least once (best-effort; apps still poll).
- [ ] Offline/airplane-mode behaviour shows an honest error, never a false success.
- [ ] Foreground-only behaviour honest: no promise of continuous listening or background polling.

## Server compatibility

- [ ] Backend supports the current and previous client version (UPDATE-01); contract changes are additive (Phase 6 only added fields and routes; `TaskCreate` bounds and the P-256 key check are the two tightenings — clients older than build 16 cannot pair).
- [ ] `contracts/openapi.yaml` matches the deployed backend; CI contracts job green.
- [ ] Runbooks reviewed ([`runbooks.md`](runbooks.md)); threat-model checklist reviewed ([`threat-model.md`](threat-model.md)).
