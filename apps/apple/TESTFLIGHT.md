# TestFlight pipeline (Windows → GitHub macOS runner, no Mac)

Builds the native iOS + watch app on a GitHub `macos-26` runner and uploads to TestFlight,
signed entirely through an **App Store Connect API key** (no Apple ID login, no local Xcode).
Adapted from the uzmini-cenu / memory-swipe / virtuve pipeline; the only structural change is
**XcodeGen instead of Expo prebuild** (this is native Swift, not Expo).

## Pieces (all in the repo)
- `apps/apple/project.yml` — XcodeGen spec. CI runs `xcodegen generate` → `Assistant.xcodeproj`.
  First build = iOS app (`lv.assistant`) + watch app (`lv.assistant.watchkitapp`), **no extra
  capabilities/entitlements**, complication excluded. Add push / app groups later, one at a time.
- `apps/apple/iOS/Info.plist`, `apps/apple/watchOS/Info.plist` — usage strings (mic on the watch
  target), watch independence keys. In the repo, not the Xcode UI.
- `apps/apple/fastlane/Fastfile` — API-key signing: registers each bundle id, imports the dist
  cert, `sigh` per identifier, manual signing per target, `gym` archive, `pilot` upload.
- `.github/workflows/ios-testflight.yml` — the build (dispatch or `v*` tag).
- `.github/workflows/check-build.yml` + `tools/asc/tf.mjs` — poll the build's processing state
  after upload (Apple takes ~10–20 min to make it VALID in TestFlight).

## One-time setup (only you can do these)

### 1. GitHub secrets
Identifiers `ASC_KEY_ID` and `ASC_ISSUER_ID` are set for you. You set the rest (PowerShell;
values are never printed or committed — they read straight from your `.secrets` / `.env.local`):

```powershell
# the ASC API private key, base64 (NOT raw PEM — a PowerShell pipe mangles PEM line
# endings/encoding and OpenSSL then rejects the key as "invalid curve name")
[Convert]::ToBase64String([IO.File]::ReadAllBytes("D:\VM Linux 2\PROJECTS\uzmini-cenu\.secrets\AuthKey_VT9T8N85PX.p8")) |
  gh secret set ASC_KEY_P8 --repo mortukans/personal-ai-assistant

# the distribution cert, base64 (no newlines)
[Convert]::ToBase64String([IO.File]::ReadAllBytes("D:\VM Linux 2\PROJECTS\uzmini-cenu\.secrets\dist.p12")) |
  gh secret set DIST_CERT_P12 --repo mortukans/personal-ai-assistant

# the cert password (paste the DIST_CERT_PASSWORD value from .env.local at the prompt)
gh secret set DIST_CERT_PASSWORD --repo mortukans/personal-ai-assistant

# your 10-char Apple Developer Team ID
gh secret set APPLE_TEAM_ID --body "YOURTEAMID" --repo mortukans/personal-ai-assistant
```

### 2. App Store Connect app record
Apple's API cannot create apps. In App Store Connect → **My Apps → +**, create an iOS app with
bundle id **`lv.assistant`** (the watch app needs no separate record). The Fastfile registers the
bundle id first, so it appears in the dropdown.

## Run it
```powershell
gh workflow run "iOS → TestFlight" --repo <owner>/personal-ai-assistant
gh run watch <run-id>
# after it goes green, confirm Apple finished processing:
gh workflow run "Check TestFlight build" --repo <owner>/personal-ai-assistant
```

## Expect red runs
This Swift has never been compiled. Read the real error, fix, push, rerun:
```powershell
gh run view <run-id> --log-failed
```
The raw `gym`/xcodebuild log is uploaded as the `build-output` artifact on every run.
