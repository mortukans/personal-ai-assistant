# Release checklist (TestFlight / Apple)

This is a **target checklist**, not a claim that any build has shipped or passed these checks. Facts come from `contracts/RESEARCH_FACTS.md` (verified 2026-12-02); items marked "verify" must be confirmed on a device.

## Platform targets

- [ ] Watch hardware: Apple Watch SE 2nd gen (2022). Its last supported OS is **watchOS 26**; watchOS 27 drops it. Do not use watchOS 27 APIs.
- [ ] watchOS deployment target **10.0** (11.0 acceptable); do **not** set it to 26.
- [ ] iOS deployment target **17.0** (18.0 acceptable).
- [ ] Watch target: "Supports Running Without iOS App Installation" enabled (independent app); verify the plist key if hand-edited (`WKRunsIndependentlyOfCompanionApp`).
- [ ] Watch networks directly with `URLSession`; WatchConnectivity is optional and opportunistic only.

## Security and secrets

- [ ] **No hardcoded keys** in source, plists, scheme env vars, or assets (grep the repo and the built archive). Provider keys are server-side only.
- [ ] Device credentials stored in Keychain only.
- [ ] Production backend URL is HTTPS; no ATS exceptions beyond local dev builds.
- [ ] No secrets in logs or crash reports.

## Privacy strings and permissions

- [ ] `NSMicrophoneUsageDescription` present in the iOS target and in the **watch app target's** Info.plist (verify placement on device; silent recording means check the grant/plist first).
- [ ] Any other used permission has a purpose string (e.g. speech recognition, notifications) written in plain language.
- [ ] App Privacy details in App Store Connect match actual data flows (audio uploaded to backend and STT/TTS providers).
- [ ] Privacy policy URL ready (required for external TestFlight).

## Build and distribution

- [ ] Signing and bundle IDs configured for iOS app, watch app, and any extensions.
- [ ] Version/build numbers incremented; archive uploaded via Xcode/Transporter.
- [ ] **Builds expire after 90 days**: calendar a re-upload before expiry.
- [ ] Internal testing: up to **100** testers, no Beta App Review.
- [ ] External testing: up to **10,000** testers; the first build of each version needs Beta App Review. Test notes and a demo/pairing path are supplied.
- [ ] Watch app installing alongside the iOS app is expected but not guaranteed (verify on device; do not promise it).

## Device verification

- [ ] **Physical-device smoke test on Apple Watch SE 2nd gen**: launch, pair/sign in on the watch, record a clip, upload, receive a result, with phone away.
- [ ] Foreground-only behavior honest: no promise of continuous listening or background polling.
- [ ] Task status refetched from the server on wake/foreground; silent push (`apns-push-type: background`, priority 5) treated as best-effort hint only.
- [ ] iPhone smoke test: pair, submit task, approve/reject, revoke device.
- [ ] Offline/airplane-mode behavior shows an honest error, never false success.

## Server compatibility

- [ ] Backend supports the **current and previous client version** (UPDATE-01); breaking contract changes bump `/v1` or are additive.
- [ ] `contracts/openapi.yaml` matches the deployed backend; CI contracts job green.
- [ ] Backend CI (ruff + pytest) green; worker CI green.
- [ ] Backup and restore tested ([`infra/backup`](../infra/backup/README.md)) and runbooks reviewed ([`runbooks.md`](runbooks.md)).
- [ ] Threat-model invariants checklist reviewed ([`threat-model.md`](threat-model.md)).
