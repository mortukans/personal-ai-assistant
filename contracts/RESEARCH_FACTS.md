# Research facts (verified 2026-12-02) — build against these

Condensed, actionable facts from the platform research pass. Flags = verify on-device / at implementation.

## Apple platform

### Deployment targets (CRITICAL)
- **Apple Watch SE 2nd gen (2022): last supported OS is watchOS 26. watchOS 27 (2026) DROPS this device.** This hardware is on its final major OS. Do NOT assume watchOS 27 APIs.
- **watchOS deployment target: 10.0** (max reach; SwiftUI `App` lifecycle + `.backgroundTask` solid from 10+). 11.0 acceptable for a tighter baseline. Do NOT set it to 26.
- **iOS deployment target: 17.0** (18.0 acceptable). The app installs on older phones even though pairing watchOS 26 needs iOS 26 on the phone itself.

### Independent watch app
- Enable via Xcode: **Watch App target → General → Deployment Info → "Supports Running Without iOS App Installation"** (off by default). This is what makes the watch app independent.
- Official guidance: **"Don't rely on WatchConnectivity to transfer data/files. Download data directly to the watch"** via your own server or CloudKit. WCSession "can't be its main data source."
- Watch networks directly with **`URLSession`** (Wi-Fi/cellular). Account setup, sign-in, permission prompts happen **on the watch**.
- `@main struct App: App { WindowGroup { ContentView() } }` (watchOS 7+ SwiftUI lifecycle).
- Flag: independence plist key is historically `WKRunsIndependentlyOfCompanionApp`; prefer the Xcode toggle, verify key if hand-editing.

### WatchConnectivity (optional opportunistic channel only)
- `WCSession.isSupported()` → `WCSession.default` → set `.delegate` → `.activate()`; check `activationState == .activated`.
- `sendMessage` — immediate, needs `isReachable == true` (both apps active). Live status only.
- `transferUserInfo` — queued, FIFO, guaranteed delivery. Background sync where every item/order matters.
- `updateApplicationContext` — latest-state-only (overwrites unsent). "Here is the current state" background sync. **Use this for pushing the latest task snapshot to the watch when the phone is around.**

### Background execution (watchOS is foreground-first)
- No continuous background execution. Do NOT promise continuous listening/polling.
- Background app refresh gives only "a few seconds"; call `setTaskCompletedWithSnapshot(_:)`. Use SwiftUI **`.backgroundTask(_:action:)`** (watchOS 9+).
- Networking that may outlive foreground → **background `URLSession`**; completion delivered via `WKURLSessionRefreshBackgroundTask`.
- No `BGTaskScheduler` on watchOS (iOS-only). Long-running background only via session APIs (workout/audio/location/extended-runtime), started in foreground.

### Audio recording on watch
- Simplest: **`presentAudioRecorderController(withOutputURL:preset:options:completion:)`**. Options: `...MaximumDurationKey` to cap clip length, `...AutorecordKey` (starts on present). Writes a file → upload via background URLSession. **Use this for push-to-talk.**
- Custom: `AVAudioRecorder(url:settings:)` (AVFoundation) for metering/custom UI.
- Mic permission key: **`NSMicrophoneUsageDescription`** in the **watch app target's** Info.plist (independent app). Flag: verify placement on-device; if recording is silent, check the grant/plist first.

### TestFlight
- Internal testers: up to **100** (no Beta App Review). External: up to **10,000** (first build per version needs Beta App Review).
- Builds expire after **90 days**.
- Flag: watch app auto-installing alongside the iOS app is "expected, verify on device" — do not promise it.

### APNs (signal to refetch, NOT a job transport)
- Silent push: `aps: { "content-available": 1 }`, headers `apns-push-type: background` (required for Apple Watch), `apns-priority: 5`.
- Best-effort, throttled, not guaranteed. Never the data/job channel. Always refetch authoritative state from the server on wake/foreground, with a fallback. Don't mix visible alert + silent in one push.

## Voice / speech (Claude has NO native audio — STT/TTS are separate providers)

### Pipeline
Record short clip on device → upload (multipart) → **STT provider** → text → **Claude (`claude-opus-5-5`, Messages API)** → text → **TTS provider** → audio → play. Claude sits strictly text-to-text.

### Upload format
- **AAC/`m4a`** for OpenAI/ElevenLabs REST (small, native on Apple devices). Or **16 kHz mono WAV (linear16)** as a lowest-common-denominator across all adapters. 16 kHz mono is sufficient for speech.

### STT providers (adapter: `SpeechToText`)
- **OpenAI**: `POST https://api.openai.com/v1/audio/transcriptions`, model **`gpt-transcribe`** (recommended). Accepts flac/mp3/mp4/mpeg/mpga/m4a/ogg/wav/webm, max 25 MB. Returns JSON `{text, languages}`; streaming supported.
  - Deprecated (shutdown 2027-02-26): `whisper-1`, `gpt-4o-transcribe*`. Don't build on these.
- **Deepgram** (alt): `POST https://api.deepgram.com/v1/listen`, `model=nova-3` (multilingual: `model=nova-3&language=multi`). Send raw bytes w/ matching Content-Type, or JSON `{url}`.

### TTS providers (adapter: `TextToSpeech`)
- **OpenAI**: `POST https://api.openai.com/v1/audio/speech`. Flag: current models (`gpt-4o-mini-tts`, `tts-1`, `tts-1-hd`) are DEPRECATED (shutdown 2027-01-06); official forward path is the Realtime API or third-party TTS. Voices incl. `marin`, `cedar`. Formats mp3/opus/aac/flac/wav/pcm; max 4096 chars. Treat as "works until shutdown."
- **ElevenLabs** (recommended forward path): `POST https://api.elevenlabs.io/v1/text-to-speech/{voice_id}`, body `model_id` (default `eleven_multilingual_v2`; `eleven_flash_v2_5` ~75ms low-latency). `output_format` query (default `mp3_44100_128`).

### Realtime (phase 2 upgrade — do not block MVP)
- OpenAI Realtime: server mints an ephemeral key via `POST /v1/realtime/client_secrets` (your API key stays server-side), client does WebRTC SDP to `POST /v1/realtime/calls`. Model `gpt-realtime-2.1`. No official Swift SDK — community packages only. Set TTL explicitly. For the watch, assume this won't work unchanged; keep phone voice fallback.

### Backend audio provider config
Default STT = `openai` (`gpt-transcribe`), default TTS = `elevenlabs` (fallback `openai`). All behind `SpeechToText`/`TextToSpeech` adapter interfaces so a provider swap is config-only. Keys from the backend secret store; never in clients.
