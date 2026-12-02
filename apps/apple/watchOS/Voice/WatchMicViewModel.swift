import SwiftUI
import AVFoundation
import AssistantKit

/// Push-to-talk flow for the watch. Records → uploads for transcription → submits a task → shows a
/// short response. Honest about offline: WATCH-02 — when offline, nothing is submitted and the user
/// is told so (never a silent success).
@MainActor
final class WatchMicViewModel: ObservableObject {
    enum Phase: Equatable { case idle, recording, transcribing, submitting, done, offline, denied, error(String) }

    @Published var phase: Phase = .idle
    @Published var transcript: String?
    @Published var responseText: String?
    @Published var voiceMode: VoiceInputMode = .requestPermission

    let recorder = WatchVoiceRecorder(maxDuration: 15)
    private let api: APIClient
    private let voiceEnabled: Bool
    private var player: AVAudioPlayer?

    init(api: APIClient, voiceEnabled: Bool = true) {
        self.api = api
        self.voiceEnabled = voiceEnabled
        refreshVoiceMode()
    }

    func refreshVoiceMode() {
        voiceMode = VoiceFallbackPolicy.mode(permission: WatchVoiceRecorder.currentPermission(),
                                             voiceFeatureEnabled: voiceEnabled)
    }

    func toggle() async {
        if recorder.isRecording { await stopAndSend() } else { await startRecording() }
    }

    func startRecording() async {
        refreshVoiceMode()
        switch voiceMode {
        case .requestPermission:
            let p = await WatchVoiceRecorder.requestPermission()
            voiceMode = VoiceFallbackPolicy.mode(permission: p, voiceFeatureEnabled: voiceEnabled)
            guard p == .granted else { phase = .denied; return }
            begin()
        case .voiceAvailable:
            begin()
        case .textOnlyFallback:
            phase = .denied
        }
    }

    private func begin() {
        do {
            try recorder.start()
            phase = .recording
            Haptics.play(.recordStart)
        } catch {
            phase = .error("Mic unavailable")
            Haptics.play(.failure)
        }
    }

    func stopAndSend() async {
        guard let url = recorder.stop() else { phase = .idle; return }
        Haptics.play(.recordStop)
        phase = .transcribing
        do {
            let t = try await api.transcribe(audioFileURL: url, contentType: "audio/m4a")
            transcript = t.transcript
            try? FileManager.default.removeItem(at: url)

            phase = .submitting
            // Submit an assistant query with a fresh idempotency key.
            let create = TaskCreate(taskType: .assistantQuery, instruction: t.transcript,
                                    requestedCapabilities: [])
            let task = try await api.createTask(create)
            // A short confirmation — NOT a fabricated answer. We confirm submission only.
            responseText = "Sent. Tracking \(String(task.id.prefix(8)))."
            phase = .done
            Haptics.play(.success)
        } catch APIError.offline {
            // WATCH-02: do not pretend. Keep nothing dangling; tell the user plainly.
            phase = .offline
            responseText = nil
            Haptics.play(.failure)
            try? FileManager.default.removeItem(at: url)
        } catch {
            phase = .error((error as? APIError)?.userMessage ?? "Failed")
            Haptics.play(.failure)
            try? FileManager.default.removeItem(at: url)
        }
    }

    func reset() { phase = .idle; transcript = nil; responseText = nil }

    /// Short spoken response playback (TTS), respecting mute.
    func speakResponse(_ text: String, muted: Bool) async {
        guard !muted else { return }
        do {
            let data = try await api.speech(text: text)
            player = try AVAudioPlayer(data: data)
            player?.play()
        } catch { /* best-effort */ }
    }
}
