# Apple apps (iPhone + Apple Watch)

SwiftUI source for the Personal AI Assistant iOS and watchOS apps, plus the shared `AssistantKit`
Swift package. **This must be built on a Mac in Xcode** — it was authored on Windows and is not
compiled here. The code is written to real, buildable quality (Swift 6 / SwiftUI, `App` lifecycle),
but you must assemble the Xcode project and targets as described below (an `.xcodeproj` is a binary
Xcode artifact that cannot be generated off-Mac).

> **Device honesty.** The target device is the **Apple Watch SE (2nd gen, 2022)**. Its **last
> supported OS is watchOS 26; watchOS 27 (2026) drops this device** — it is on its final major OS.
> We therefore set the **watchOS deployment target to 10.0** and the **iOS deployment target to
> 17.0** for maximum reach, and avoid watchOS 27 APIs. (Pairing a watchOS 26 watch needs iOS 26 on
> the phone, but the iOS app itself still installs on iOS 17+.)

---

## 1. File tree

```
apps/apple/
├─ README.md                      ← this file
├─ AssistantKit/                  ← shared Swift Package (platform-agnostic; no SwiftUI/UIKit)
│  ├─ Package.swift               ← iOS 17 / watchOS 10 / macOS 14 (macOS = test host only)
│  ├─ Sources/AssistantKit/
│  │  ├─ AppConfig.swift          ← configurable backend URL + Wire (JSON/date coders)
│  │  ├─ AssistantSession.swift   ← bundles config + tokens + APIClient + SSEClient
│  │  ├─ TaskStore.swift          ← @MainActor ObservableObject; truthful state reconstruction
│  │  ├─ SubmissionOutcome.swift  ← honest submit results (WATCH-02 no false submission)
│  │  ├─ Models/
│  │  │  ├─ Enums.swift           ← TaskState, TaskType, Capability, RiskClass, EventType, ApprovalDecision
│  │  │  ├─ JSONValue.swift       ← type-erased JSON for event payloads
│  │  │  ├─ Task.swift            ← AssistantTask, TaskCreate, TaskDetail (+ artifacts, diffArtifact)
│  │  │  ├─ Artifact.swift        ← ArtifactMeta (diff / log metadata; kind with unknown escape)
│  │  │  ├─ Event.swift           ← Event, EventCreate
│  │  │  ├─ CodingResult.swift    ├─ Approval.swift  ├─ Device.swift  ├─ Worker.swift
│  │  │  ├─ Project.swift  ├─ Conversation.swift  └─ Auth.swift (TokenPair, Me, pairing, Health, Transcription)
│  │  │  └─ AssistantTurn.swift   ← AssistantTurnRequest / AssistantTurn / ProposedTask / ConversationSummary (§13)
│  │  ├─ Networking/
│  │  │  ├─ APIClient.swift       ← every endpoint; Bearer injection; 401→refresh retry
│  │  │  ├─ APIError.swift        ← typed errors (incl. .offline)
│  │  │  ├─ Transport.swift       ← URLSession seam (testable)
│  │  │  └─ SSEClient.swift       ← Server-Sent-Events for live task events (iOS)
│  │  ├─ Auth/
│  │  │  ├─ TokenStore.swift      ← KeychainTokenStore (Security) + InMemoryTokenStore
│  │  │  ├─ TokenProvider.swift   ← actor; one-refresh-at-a-time; self-refresh
│  │  │  └─ DeviceKey.swift       ← P-256 device identity (CryptoKit) + Keychain / in-memory stores (§14)
│  │  ├─ Voice/
│  │  │  ├─ VoiceInput.swift         ← VoiceFallbackPolicy (VOICE-01, pure/testable)
│  │  │  ├─ RecorderStopReason.swift ← manual vs cap auto-stop classification (pure/testable)
│  │  │  └─ WatchMicFlow.swift       ← watch push-to-talk phase reducer (pure/testable)
│  │  └─ Connectivity/
│  │     ├─ WatchSnapshot.swift          ← opportunistic phone→watch snapshot type
│  │     ├─ PendingSnapshotQueue.swift   ← pure "queue until WCSession activates" helper (§14)
│  │     └─ WatchSnapshotPublisher.swift ← updateApplicationContext push; flushes the queue on activation
│  └─ Tests/AssistantKitTests/
│     ├─ Fixtures/ (coding-result / event-stream / task-create .json — copied from contracts/fixtures)
│     ├─ Support/StubTransport.swift
│     ├─ ModelCodableTests.swift  ├─ APIClientTests.swift  ├─ TaskStoreStateTests.swift
│     ├─ VoiceFallbackTests.swift ├─ SubmissionPolicyTests.swift ├─ WatchSnapshotTests.swift
│     ├─ PairingAndBackendURLTests.swift ├─ TransportErrorMappingTests.swift
│     ├─ RecorderStopReasonTests.swift ├─ WatchMicFlowTests.swift
│     ├─ DeviceKeyTests.swift └─ PendingSnapshotQueueTests.swift
│
├─ iOS/                           ← iOS App target source (SwiftUI)
│  ├─ App/ (AssistantApp @main, AppModel, RootView, PushDelegate)
│  ├─ Connectivity/PhoneConnectivity.swift
│  ├─ Home/HomeView.swift
│  ├─ Assistant/ (AssistantView, ChatViewModel)
│  ├─ Tasks/ (TasksView, NewTaskView [composer], TaskDetailView, StatusTimelineView)
│  ├─ Diff/DiffReviewView.swift      (fetches + renders the uploaded patch and command logs)
│  ├─ Projects/ (ProjectsView, AddProjectView)
│  ├─ Connections/ (ConnectionsView, PairingCodeViews [Pair another device / Pair a PC])
│  ├─ Settings/SettingsView.swift   (+ DiagnosticsView; backend URL applies live)
│  ├─ Onboarding/OnboardingView.swift (backend URL → pairing code; device-key seam)
│  ├─ Voice/ (AudioRecorder [AVFoundation], RecordingIndicator)
│  ├─ Components/ (Badges, ApprovalCard)
│  ├─ Support/Formatting.swift
│  └─ Resources/Info-iOS.sample.plist
│
└─ watchOS/                       ← Watch App target source (independent)
   ├─ App/ (WatchApp @main, WatchModel, WatchDelegate, Haptics)
   ├─ Connectivity/WatchConnectivityManager.swift
   ├─ Voice/ (WatchVoiceRecorder, AudioRecorderControllerPresenter, BackgroundUpload)
   ├─ Views/ (WatchRootView [+pairing], WatchMicView, WatchTasksView, WatchApprovalsView)
   ├─ Intents/TalkIntent.swift         (App Intent entry point + Shortcut)
   ├─ Complication/AssistantComplication.swift  (WidgetKit — belongs to a Widget Extension target)
   ├─ Support/WatchFormatting.swift
   └─ Resources/Info-watch.sample.plist
```

---

## 2. Xcode assembly (≈ 10 minutes)

1. **Create the app project.** Xcode → New → App. Interface **SwiftUI**, Language **Swift**. Set the
   iOS **deployment target to 17.0**. Choose your Team and a bundle id, e.g. `com.yourco.assistant`.
2. **Add the watchOS target.** File → New → Target → **Watch App** (SwiftUI; _not_ "Watch App with
   New Companion iOS App" since you already have the iOS app — use "Watch App for iOS App" so they
   pair). Set its **deployment target to 10.0**.
3. **Make the watch app independent.** Select the **Watch App** target → **General → Deployment
   Info → enable "Supports Running Without iOS App Installation."** (If you hand-edit instead, the
   historical plist key is `WKRunsIndependentlyOfCompanionApp` — prefer the toggle.)
4. **Add the AssistantKit package.** File → Add Package Dependencies → **Add Local…** → select
   `apps/apple/AssistantKit`. Add the `AssistantKit` library product to **both** the iOS App target
   and the Watch App target (Frameworks, Libraries, and Embedded Content).
5. **Add the source files to the right targets:**
   - Everything under `iOS/` → iOS App target only.
   - Everything under `watchOS/` → Watch App target only, **except**
     `watchOS/Complication/AssistantComplication.swift`.
   - `WatchSnapshotPublisher`/`WatchSnapshot` live in AssistantKit, so both apps get them for free.
6. **Complication (optional).** Add a **Widget Extension** target (watchOS), add `AssistantKit` to
   it, and move `AssistantComplication.swift` into **that** target. It has its own `@main`; keep it
   out of the Watch App target (two `@main`s won't compile). Configure an **App Group**
   (`group.com.yourco.assistant`) shared by the Watch App and the extension, and update the suite
   name in `SharedState`.
7. **Info.plist keys** (see the two `*.sample.plist` files for exact values):
   - iOS target: `NSMicrophoneUsageDescription`; `UIBackgroundModes` = `remote-notification`,
     `fetch`; `ASSISTANT_BACKEND_URL`; (dev only) `NSAppTransportSecurity → NSAllowsLocalNetworking`.
   - **Watch target: `NSMicrophoneUsageDescription` MUST be here** (the independent app records on
     the watch); `ASSISTANT_BACKEND_URL`; `WKBackgroundModes` = `remote-notification`; (dev only)
     the ATS local-networking exception.
8. **Capabilities.** iOS target: **Push Notifications** + Background Modes (Remote notifications,
   Background fetch). Both targets: **Keychain Sharing** is *not* required (phone and watch keep
   separate sessions by design); only add a shared Keychain Access Group if you later want a shared
   session (then set `accessGroup` in `KeychainTokenStore`).
9. **Signing / bundle ids (placeholders to replace):**
   - iOS: `com.yourco.assistant`   ·   Watch App: `com.yourco.assistant.watchkitapp`
   - Widget ext: `com.yourco.assistant.watchkitapp.complication`
   - Keychain service strings in `AppModel`/`WatchModel`: `com.example.assistant.*` → your ids.
   - App Group + background upload identifier `com.example.assistant.watch.upload`.
10. **Backend URL.** Default is `http://localhost:8077` (dev). Override per build via the
    `ASSISTANT_BACKEND_URL` Info.plist value, or at runtime on the **Onboarding** screen (before
    pairing) / in **Settings** (after). The URL is validated (http/https + host), persisted, and
    the session is rebuilt immediately — no relaunch. Use HTTPS for anything but localhost; the
    supported remote path is Tailscale (`tailscale serve` / `tailscale cert`). No ATS exceptions
    beyond local networking ship in the apps.

### First run (fresh TestFlight install, nothing paired yet)

1. **Set the URL.** Open the iPhone app → Onboarding → enter the backend URL (e.g.
   `https://my-pc.tailnet.ts.net`) → **Continue**. If the host can't be reached you'll see
   "Can't reach host:port" (not "offline") — fix the URL or start the backend, then continue.
2. **Pair the first device with a CLI code.** On the backend host run
   `python -m app.cli pair-code`; it prints a lowercase `xxxx-xxxx-xxxx` code. Type it (case
   doesn't matter) → **Pair this iPhone**. A wrong/used/expired code is shown as an error with
   that explanation — the app never silently moves on.
3. **Pair the Apple Watch.** iPhone → **Connections → Pair another device** shows a fresh code
   with an expiry countdown and a **Copy** button. On the watch, the pairing screen has its own
   backend URL field (pre-filled from the phone's snapshot only if the watch had no URL yet; the
   watch stays independent) — enter the URL and the code → **Pair**.
4. **Pair a PC.** iPhone → **Connections → Pair a PC** shows the exact command,
   `python -m worker.pair <challenge>`, with **Copy command**. Run it in `services/pc-worker`,
   then start the worker; it appears under **Workers** once it heartbeats.

While visible, the Tasks list refreshes every ~10 s (and on foreground), the task detail follows a
long-lived SSE stream and reconnects from its event cursor until the task is terminal, Home shows
pending approvals from `GET /v1/approvals?status=pending` without opening a task, and the watch
polls every ~10 s while active.

### Running a coding task from the phone (Phase 3)

1. **Add a project.** Projects → **+** → display name, the PC it runs on (worker picker shows
   online/offline), and a logical `path_key`. The phone never sends a filesystem path: on the PC,
   map the key in `services/pc-worker/.env`, e.g.
   `WORKER_PROJECTS={"backend": "C:\\repos\\backend"}`. A task whose key the worker can't map
   fails instead of guessing.
2. **New task.** Tasks → **+** (or Home → **New task**) → instruction, project (the worker is the
   project's), capability toggles (defaults `read_repo`, `edit_branch`, `run_tests`; `git_commit` /
   `git_push` are marked as needing approval), runtime cap (10/30/60 min) and "require my review"
   (on by default). Create → `POST /v1/tasks` with a fresh `client_request_id`; the detail opens
   only after the server confirms. Offline/transport errors are shown as "nothing was submitted".
3. **Review the evidence.** Once a result exists, the task detail offers **Review diff & logs**: the
   file-level summary and test evidence from the verified result, plus the worker's uploaded
   artifacts (`GET /v1/tasks/{id}/artifacts`). The `kind == diff` artifact is fetched as text and
   rendered monospaced with `+`/`-` tinting and dimmed headers (capped at 4000 lines with a
   "truncated" note); each `log` artifact opens the same way. If the worker uploaded no diff the
   screen says "No diff was uploaded for this task" — the button is never hidden.
4. **Retry** on a failed/canceled/expired task creates a **new** task with the same project,
   worker, capabilities, runtime cap and review flag and a fresh idempotency key, and tells you
   its id (or why nothing was submitted).

### Asking, proposing and approving (Phase 5)

Both clients go through the **intent step** `POST /v1/assistant/turns` (BUILD_SPEC §13): the server
answers *or* proposes a task; it never creates one. A task exists only after the user confirms and
the client itself calls `POST /v1/tasks` with its own fresh `client_request_id`
(`TaskCreate(from: proposedTask)`).

- **Phone chat.** Assistant tab → type or dictate → Send → `{source: "phone", conversation_id}`
  (the newest conversation from `GET /v1/conversations` is resumed; the first turn creates one).
  An answer is appended as the assistant bubble (speakable, mute respected). A proposed task is
  shown as an inline card — project, instruction, capabilities, cap, review flag — with
  **Create task / Dismiss**; Create → banner "Task created · <8-char id>" and the Tasks list
  refreshes. On any failure the user message stays and no reply is invented.
- **Watch push-to-talk.** Mic → record (15 s cap) → transcript shown with **Confirm / Retry**
  (Retry discards; nothing is sent) → Confirm → `{source: "watch"}`. An answer is shown and spoken
  once (plus a replay button; `watchMuted` respected). A proposed task is shown as
  `"<project>: <instruction>"` with **Run / Cancel**; Run → `POST /v1/tasks` → "Task <id> created"
  and the Tasks list refreshes. Offline/error phases say plainly that nothing was sent (WATCH-02).
  The phase transitions are the pure `WatchMicFlow` reducer in AssistantKit.
- **Recorder auto-stop (both platforms).** Hitting the duration cap is handled exactly like a
  manual stop: the recorder's `onAutoStop` hands the clip to the view-model, which transcribes it
  (phone → draft field, watch → Confirm/Retry). `RecorderStopReason` tells a cap stop from
  `stop()`/`cancel()`; a clip is never discarded by the cap, and cancel still deletes the file.
- **Watch audio fallback.** If the AAC recorder cannot start, the watch retries once with Linear PCM
  16 kHz mono 16-bit (`.wav`) and uploads it as `audio/wav`.
- **Approvals (git_push).** Home, the task detail and the watch show the approval's
  `action_summary` verbatim (the exact `git push origin <branch>`), the countdown and the action
  fingerprint; deny-on-expiry disables the buttons. Every decision re-fetches the task and the
  pending list. After the decision the detail shows one line, "Push approved/rejected at …", from
  `TaskDetail.last_approval`; a rejection leaves the task `running` (the worker finishes without
  pushing) — it is not a failure.
- **Watch background refresh.** When the app leaves the foreground, and again after every
  background refresh, the watch schedules `WKApplication.scheduleBackgroundRefresh` ~15 min ahead.
  The refresh (delivered to `WatchDelegate` as `WKApplicationRefreshBackgroundTask`) re-fetches
  tasks + pending approvals and plays the approval haptic when an approval id not seen before
  appears.

### Hardening (Phase 6, BUILD_SPEC §14)

- **Device key.** Both apps create a real CryptoKit **P-256** keypair on first pairing
  (`DeviceKey.loadOrCreate`). Only the 32-byte private scalar is stored, as one Keychain generic
  password under service `lv.assistant.device-key` (`AfterFirstUnlockThisDeviceOnly`, not
  synchronizable — it never reaches iCloud Keychain). `pair/finish` sends `public_key` = base64 of
  the 65-byte X9.63 (`0x04…`) public key, which the backend validates (422 otherwise) and
  fingerprints (`public_key_fingerprint` = first 16 hex of SHA-256). Settings shows the local
  fingerprint next to the server's. The backend does not verify signatures yet; `DeviceKey.sign`
  is the hook. Sign-out and delete-me keep the key (it is an install identity, not a session).
- **Push registration.** iOS calls `registerForRemoteNotifications()` at launch; the token
  (`PushDelegate`) is sent to `PUT /v1/devices/{id}/push-token {token, platform: "ios",
  environment}` once paired and again right after pairing; sign-out `DELETE`s it. The watch does
  the same via `WKApplication.shared().registerForRemoteNotifications()` after pairing and
  `WatchDelegate.didRegisterForRemoteNotifications(withDeviceToken:)` (`platform: "watchos"`).
  `environment` is `sandbox` for `#if DEBUG` builds and `production` otherwise — TestFlight builds
  are production-APNs builds, so this is correct for them. **Status quo of the project files:**
  `iOS/Info.plist` has `UIBackgroundModes` = `remote-notification`, `fetch`; `watchOS/Info.plist`
  has no `WKBackgroundModes`; `project.yml`/fastlane add **no** Push Notifications capability, so
  there is no `aps-environment` entitlement and APNs currently answers with
  `didFailToRegister…` — Settings → "APNs token" shows that honestly. Add the capability (and the
  profile) and the flow works unchanged.
- **Workers: pause / resume / remove.** Connections → swipe or long-press a worker row:
  Pause → `POST /v1/workers/{id}/pause` (the row shows a **Paused** badge; the worker keeps
  heartbeating but claims nothing), Resume → `/resume`, Remove → confirmation dialog →
  `DELETE /v1/workers/{id}` (token revoked; in-flight tasks return to the queue). Every action
  re-fetches the list; errors are shown under the section.
- **Export / delete.** Settings → **Export my data** → `GET /v1/me/export` written to
  `assistant-export-<yyyyMMdd-HHmmss>.json` in the temp directory and offered through a
  `ShareLink` (nothing is shared without a tap). **Delete all my data** → confirmation →
  `DELETE /v1/me` → local sign-out (tokens cleared, Onboarding shows). A refused delete says
  "Nothing was deleted" and keeps the session.
- **WatchConnectivity first snapshot.** A snapshot pushed before `WCSession` activation completes
  is queued (newest only, `PendingSnapshotQueue`) and sent from `activationDidCompleteWith`; the
  watch re-reads `receivedApplicationContext` on activation too.
- **Tasks filter.** Local over the unfiltered store (`TaskStore.tasks(filteredBy:)`), covered by
  `TaskStoreStateTests.testLocalFilterNeverTouchesTheUnfilteredList`.

### Build & test
- Open the project in Xcode on a Mac; select the iOS or Watch scheme and Run.
- Unit tests: `cd apps/apple/AssistantKit && swift test` (runs on the Mac host, no simulator), or run
  the `AssistantKitTests` scheme in Xcode. These cover the client-side logic without a device.

---

## 3. Architecture & invariants honored

- **Independent watch.** The Watch App authenticates and fetches directly over `URLSession`
  (`AssistantSession` with its own Keychain session). **WatchConnectivity is opportunistic only** —
  `updateApplicationContext` pushes the latest snapshot phone→watch, clearly labeled possibly-stale;
  it is never the data source. Everything works with the phone absent.
- **No false success.** `TaskStore.verifiedOutcome(for:)` reports success **only** when the server
  task state is `completed` *and* a machine-verified `CodingResult` (`status == completed`) is
  present. A completed task without a verified result shows "verifying…", never a green checkmark.
  `TaskState.Lifecycle` distinguishes **drafted / submitted / executing / succeeded / failed**.
- **Truthful submission (WATCH-02).** `SubmissionOutcome` only reports `.submitted` when the server
  acknowledged. Offline → `.failedOffline` (or `.queuedLocally` when the caller opts in); the watch
  shows "Offline — not sent" and never pretends.
- **Transparency.** Tasks and approvals show the exact **machine / project / branch** they run under
  (`ExecutionContextRow`). Approvals show the exact action, the risk class, an expiry countdown, and
  the action fingerprint; **deny-on-expiry** disables the buttons when the timer hits zero.
- **git_push etc.** Sensitive capabilities are flagged; the diff screen is review-only and states
  that commit/push need a separate, fresh approval. The client never implies git_write.
- **Idempotency.** `TaskCreate` carries a `client_request_id`; "Retry" creates a **new** task with a
  fresh key (never a silent re-run). The event cursor (`?after=<sequence>`) makes event catch-up
  lossless and de-duplicated.
- **Auth.** Tokens live in the **Keychain** (`AfterFirstUnlockThisDeviceOnly`, device-only). A 401 on
  an authenticated call triggers exactly one refresh-and-retry (collapsed by the `TokenProvider`
  actor); a failed refresh clears the session and routes to onboarding.
- **Voice (VOICE-01).** `VoiceFallbackPolicy` (pure, tested) decides voice vs. text: mic denied /
  unavailable / feature off → **text entry only**, with copy. Recording caps duration (a cap stop is
  transcribed like a manual stop); a transcript is shown for review and **never auto-submitted**.
- **The human confirms before a task exists.** `/v1/assistant/turns` only answers or proposes;
  the task is created by the client after Create task (phone) / Run (watch), never implicitly.
- **Accessibility.** Dynamic Type (text styles throughout), VoiceOver labels/values on chips,
  approvals, timeline, recorder; non-colour cues (lock glyph for sensitive risk, "Recording" label);
  TTS is mutable (no-audio mode).
- **No secrets in clients.** No bearer tokens or API keys in source. STT/TTS run server-side; the
  client only uploads audio and plays returned audio. Backend URL is configurable.

---

## 4. Test coverage vs. hardware-only

**Covered by `AssistantKitTests` (run on the Mac host, no device):**

| Area | Test file | IDs / invariants |
|---|---|---|
| Model Codable vs. contract fixtures | `ModelCodableTests` | enum raw values, capability→risk map, approval deny-on-expiry, unknown-event tolerance, `TaskDetail.artifacts` (default empty; diff found by `kind`; unknown kinds tolerated); `AssistantTurn` answer vs proposed task, `TaskCreate(from:)` fresh key, `TaskDetail.last_approval` + `decided_by`, `ConversationSummary` |
| APIClient request building + 401 refresh | `APIClientTests` | **AUTH-02**; path/method/headers/body; query & event cursor; 409 conflict (**APR-01/02** surface); multipart upload shape; artifact list + raw-text fetch (UTF-8 with replacement, 404 → `.notFound`); `POST /v1/assistant/turns` body (`source`, optional `conversation_id`); `GET /v1/conversations`; `PUT`/`DELETE …/push-token` body + platform/environment; worker pause/resume/remove routes; `GET /v1/me/export` raw bytes; `DELETE /v1/me` |
| Watch push-to-talk reducer | `WatchMicFlowTests` | auto-stop → transcribing; Confirm → sending; Retry → idle; answer vs proposed task; Run → creatingTask → taskCreated; Cancel → idle; offline/error honesty; recording only from resting phases |
| Recorder stop classification | `RecorderStopReasonTests` | app stop = manual (not re-reported); cap = continue to transcription; failed finish = reported with no clip |
| View-model state transitions | `TaskStoreStateTests` | drafted→submitted→executing→succeeded/failed; **no false success**; lossless event merge; **WATCH-02** offline keeps draft |
| Voice fallback | `VoiceFallbackTests` | **VOICE-01** (granted/undetermined/denied/disabled/no-hardware) |
| Submission honesty | `SubmissionPolicyTests` | **WATCH-02** at policy level |
| Opportunistic snapshot | `WatchSnapshotTests` | WC application-context round trip (incl. optional `backendURL`), staleness, worker online window |
| Device identity | `DeviceKeyTests` | public key = base64 of 65-byte X9.63 (`0x04`); stable across loads (in-memory store); corrupt blob replaced; fingerprint = 16 hex; sign/verify; old 32-byte stub rejected; `PairFinishRequest.public_key` shape |
| WC first-snapshot queue | `PendingSnapshotQueueTests` | queued before activation, flushed after, newest-only, host no-op |
| Backend URL + pairing input | `PairingAndBackendURLTests` | scheme/host validation, normalization, override persistence; pairing codes lowercased + trimmed |
| Reachability copy | `TransportErrorMappingTests` | `.offline` only for no-network; unreachable host → "Can't reach host:port" |

**Hardware- / device-only (cannot be unit-tested here):**

- **WATCH-01 / WATCH-03** — real on-wrist mic capture, haptics, upload timing, the SE 2 battery/perf
  envelope, and complication rendering. Require a physical Apple Watch SE (2nd gen).
- **Real audio** — AVAudioRecorder / `presentAudioRecorderController` capture, metering, and TTS
  playback need a device/simulator with audio.
- **APNs / PUSH-01 end-to-end** — silent-push delivery and background wake are device + APNs. The
  refetch *logic* (`handlePushRefetch` / `backgroundRefresh`) is present and deterministic; delivery
  is not unit-testable.
- **PAIR-01 full flow** — depends on the live backend pairing endpoints; the device keypair itself
  is real and host-tested (`DeviceKeyTests`), the Keychain store is device-only.
- Live SSE streaming against a real server (the parser is covered indirectly; a socket is not).

---

## 5. `// XCODE:` items (project wiring you must do on the Mac)

- Enable **"Supports Running Without iOS App Installation"** on the Watch App target (step 3).
- Set **Info.plist** keys per target, incl. **`NSMicrophoneUsageDescription` on the watch target**
  (step 7); add Push Notifications + Background Modes capabilities (step 8).
- Put `AssistantComplication.swift` in a **Widget Extension** target only; configure an **App Group**
  and update `SharedState` suite name (step 6).
- Replace **bundle-id / keychain-service / App-Group / background-session** placeholders
  (`com.example.assistant.*`, `group.com.example.assistant`, `com.example.assistant.watch.upload`).
- `KeychainTokenStore(accessGroup:)` — only set if you intend a shared phone/watch session.
- **Push Notifications capability** on both targets (`aps-environment`): not in `project.yml` or the
  fastlane profiles yet. `PushDelegate` / `WatchDelegate` already register the token with
  `PUT /v1/devices/{id}/push-token`; until the capability exists APNs refuses and Settings says so.

## 6. `// VERIFY:` items (confirm on-device or when the backend grows)

- **Device keypair** is a software P-256 key in the Keychain (`DeviceKey`). Moving it into the
  Secure Enclave (`SecureEnclave.P256.Signing.PrivateKey`) is an optional follow-up: the public key
  shape sent at pairing would not change.
- **`presentAudioRecorderController`** lives on `WKInterfaceController`; using it from a pure SwiftUI
  watch app needs a hosted controller. We default to `WatchVoiceRecorder` (AVAudioRecorder); the
  presenter is provided for teams that add a `WKInterfaceController` host.
- **Background upload** (`BackgroundUpload`, `WatchDelegate` URL-session case) — the transcription
  response for an upload started before backgrounding arrives via the session delegate; wire
  `urlSession(_:task:didCompleteWithError:)` / `didReceive data` when you move uploads off the
  foreground path. The foreground push-to-talk flow awaits the transcript inline and is complete.
- **Mic plist placement** — if watch recording is silent, check `NSMicrophoneUsageDescription` is on
  the **watch** target and the grant was given on the watch.
- **Retry cap/review flag** (`TaskDetail.maxRuntimeSeconds` / `requiresReview`) — decoded when
  present, but the openapi `TaskDetail` and the backend do not return them today (only
  `ClaimedTask` does), so Retry falls back to the contract defaults (1800 s / review on). Add the
  two fields to `TaskDetail` server-side to make Retry fully faithful.
- **Diff rendering on device** (`DiffReviewView`) — the renderer is a lazy `List` of one `Text` per
  line (4000-line cap); confirm scrolling stays smooth on a large patch and that the per-row
  `listRowBackground` tint applies on iOS 17.
- **Providers** (`ConnectionsView`) — phase-3 integration connect has no contract endpoint yet;
  buttons are present and disabled. Export/delete are wired (`GET /v1/me/export`, `DELETE /v1/me`).
- **Watch auto-install** alongside the iOS app is "expected, verify on device" — not promised.

---

## 7. TestFlight notes (from the research sheet)

Internal testers up to 100 (no Beta App Review); external up to 10,000 (first build per version needs
Beta App Review). Builds expire after 90 days. The watch app auto-installing alongside the iOS app is
expected but should be verified on-device, not promised.
