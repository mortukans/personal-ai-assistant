import SwiftUI
import Combine
import AVFoundation
import AssistantKit

/// Push-to-talk flow for the watch (BUILD_SPEC §13). Records → transcribes → shows the transcript
/// for **Confirm / Retry** → `POST /v1/assistant/turns {source: "watch"}` → either an answer (shown
/// and spoken, mute respected) or a proposed task shown as `"<project>: <instruction>"` with
/// **Run / Cancel** → `POST /v1/tasks`. Nothing is auto-submitted.
///
/// The phase transitions live in the pure `WatchMicFlow` reducer (unit-tested in AssistantKit);
/// this class only performs side effects and feeds events. Honest about offline: WATCH-02 — when
/// offline, nothing is submitted and the user is told so (never a silent success).
@MainActor
final class WatchMicViewModel: ObservableObject {
    typealias Phase = WatchMicPhase

    @Published private(set) var phase: Phase = .idle
    /// The last transcript, kept for display alongside the answer / proposal.
    @Published private(set) var transcript: String?
    @Published var voiceMode: VoiceInputMode = .requestPermission

    let recorder = WatchVoiceRecorder(maxDuration: 15)
    private let api: APIClient
    private let voiceEnabled: Bool
    /// Called after the server confirmed a task created from a proposal (WatchModel refreshes).
    private let onTaskCreated: @MainActor () async -> Void
    private var player: AVAudioPlayer?
    private var recorderChanges: AnyCancellable?

    init(api: APIClient, voiceEnabled: Bool = true,
         onTaskCreated: @escaping @MainActor () async -> Void = {}) {
        self.api = api
        self.voiceEnabled = voiceEnabled
        self.onTaskCreated = onTaskCreated
        refreshVoiceMode()
        // The recorder is a nested ObservableObject; without this its timer and meter never redraw.
        recorderChanges = recorder.objectWillChange.sink { [weak self] in self?.objectWillChange.send() }
        // The cap ended the recording: continue exactly like a manual stop.
        recorder.onAutoStop = { [weak self] url in
            Task { @MainActor in await self?.handleAutoStop(url) }
        }
    }

    /// Mirrors the `watchMuted` `@AppStorage` flag the mic screen toggles (same UserDefaults key).
    var isMuted: Bool { UserDefaults.standard.bool(forKey: "watchMuted") }

    func refreshVoiceMode() {
        voiceMode = VoiceFallbackPolicy.mode(permission: WatchVoiceRecorder.currentPermission(),
                                             voiceFeatureEnabled: voiceEnabled)
    }

    private func apply(_ event: WatchMicEvent) {
        phase = WatchMicFlow.reduce(phase, event)
    }

    // MARK: - Recording

    func toggle() async {
        if recorder.isRecording { await stopRecording() } else { await startRecording() }
    }

    func startRecording() async {
        if phase == .denied { apply(.reset) }   // permission may have been granted in Settings since
        guard phase.canStartRecording else { return }
        refreshVoiceMode()
        switch voiceMode {
        case .requestPermission:
            let p = await WatchVoiceRecorder.requestPermission()
            voiceMode = VoiceFallbackPolicy.mode(permission: p, voiceFeatureEnabled: voiceEnabled)
            guard p == .granted else { apply(.permissionDenied); return }
            begin()
        case .voiceAvailable:
            begin()
        case .textOnlyFallback:
            apply(.permissionDenied)
        }
    }

    private func begin() {
        transcript = nil
        do {
            try recorder.start()
            apply(.recordingStarted)
            Haptics.play(.recordStart)
        } catch {
            apply(.recorderFailed("Mic unavailable"))
            Haptics.play(.failure)
        }
    }

    /// The user tapped stop: transcribe, then wait for confirmation.
    func stopRecording() async {
        guard let url = recorder.stop() else {
            apply(.recorderFailed(WatchMicFlow.noClipMessage))
            return
        }
        Haptics.play(.recordStop)
        apply(.stopRequested)
        await transcribe(url)
    }

    /// The cap ended the recording: same path as a manual stop (a clip is never discarded by a cap).
    private func handleAutoStop(_ url: URL?) async {
        Haptics.play(.recordStop)
        apply(.autoStopped(hasClip: url != nil))
        guard let url else { Haptics.play(.failure); return }
        await transcribe(url)
    }

    private func transcribe(_ url: URL) async {
        defer { try? FileManager.default.removeItem(at: url) }
        do {
            let t = try await api.transcribe(audioFileURL: url, contentType: recorder.contentType)
            transcript = t.transcript
            apply(.transcribed(t.transcript))
        } catch {
            apply(.failed(Self.failure(error)))
            Haptics.play(.failure)
        }
    }

    // MARK: - Confirm / Retry

    /// Confirm the transcript → the intent step. An answer is shown and spoken once; a proposed
    /// task waits for Run / Cancel. Nothing is created here.
    func confirmTranscript() async {
        guard case .confirmTranscript(let text) = phase else { return }
        apply(.confirm)
        do {
            let turn = try await api.assistantTurn(AssistantTurnRequest(text: text, source: .watch))
            if let proposed = turn.proposedTask {
                apply(.turnProposedTask(proposed))
                Haptics.play(.notice)
            } else {
                let answer = turn.answerText ?? ""
                apply(.turnAnswered(answer))
                if case .answer(let spoken) = phase {
                    Haptics.play(.success)
                    await speakResponse(spoken, muted: isMuted)
                } else {
                    Haptics.play(.failure)
                }
            }
        } catch {
            apply(.failed(Self.failure(error)))
            Haptics.play(.failure)
        }
    }

    /// Discard the transcript and go back to idle (nothing was sent).
    func retry() {
        transcript = nil
        apply(.retry)
    }

    // MARK: - Run / Cancel

    /// `POST /v1/tasks` from the proposal with a fresh `client_request_id`; success is reported
    /// only after the server confirmed, and the task list is refreshed so it is tracked.
    func runProposedTask() async {
        guard case .proposedTask(let proposed) = phase else { return }
        apply(.run)
        do {
            let task = try await api.createTask(TaskCreate(from: proposed))
            apply(.taskCreated(task.id))
            Haptics.play(.success)
            await onTaskCreated()
        } catch {
            apply(.failed(Self.failure(error)))
            Haptics.play(.failure)
        }
    }

    func cancelProposal() { apply(.cancelProposal) }

    func reset() {
        transcript = nil
        apply(.reset)
    }

    // MARK: - TTS

    /// Short spoken response playback (TTS), respecting mute.
    func speakResponse(_ text: String, muted: Bool) async {
        guard !muted else { return }
        do {
            let data = try await api.speech(text: text)
            player = try AVAudioPlayer(data: data)
            player?.play()
        } catch { /* best-effort */ }
    }

    private static func failure(_ error: any Error) -> WatchMicFailure {
        if let e = error as? APIError {
            if case .offline = e { return .offline }
            return .message(e.userMessage)
        }
        return .message(error.localizedDescription)
    }
}
