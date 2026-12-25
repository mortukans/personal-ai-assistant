import Foundation
import AVFoundation
import AssistantKit

/// iOS voice capture via AVAudioRecorder → AAC/m4a (small, native; matches the backend's accepted
/// upload formats, RESEARCH_FACTS). Exposes metering for the waveform and a hard duration cap.
///
/// VOICE-01: callers must consult `VoiceFallbackPolicy` with `currentPermission()` and render text
/// entry when the mic is denied/unavailable — this recorder never silently no-ops.
///
/// Auto-stop (BUILD_SPEC §13): when the cap ends the recording on its own, `onAutoStop` fires with
/// the clip's URL (or nil if the recorder failed) so the view-model continues to transcription
/// exactly as after a manual stop. `stop()`/`cancel()` set `stopRequested` first, so the delegate
/// callback they trigger is classified `.manual` by `RecorderStopReason` and NOT reported again.
@MainActor
final class AudioRecorder: NSObject, ObservableObject {
    @Published private(set) var isRecording = false
    @Published private(set) var level: Float = 0        // 0...1 normalized, for the waveform
    @Published private(set) var elapsed: TimeInterval = 0

    /// Fired on the main actor when the recording ended without `stop()`/`cancel()`. The URL is the
    /// intact clip to transcribe; nil means the recorder failed (the view-model shows an error).
    var onAutoStop: (@MainActor (URL?) -> Void)?

    private var recorder: AVAudioRecorder?
    private var meterTimer: Timer?
    private var fileURL: URL?
    private var stopRequested = false
    let maxDuration: TimeInterval

    init(maxDuration: TimeInterval = 30) { self.maxDuration = maxDuration }

    /// Maps AVFoundation permission to the testable `MicPermission`.
    static func currentPermission() -> MicPermission {
        switch AVAudioApplication.shared.recordPermission {
        case .granted: return .granted
        case .denied: return .denied
        case .undetermined: return .undetermined
        @unknown default: return .undetermined
        }
    }

    static func requestPermission() async -> MicPermission {
        await withCheckedContinuation { cont in
            AVAudioApplication.requestRecordPermission { granted in
                cont.resume(returning: granted ? .granted : .denied)
            }
        }
    }

    /// Starts recording. Throws if the session can't be configured; the UI shows the text fallback.
    func start() throws {
        let session = AVAudioSession.sharedInstance()
        try session.setCategory(.playAndRecord, mode: .spokenAudio, options: [.duckOthers, .defaultToSpeaker])
        try session.setActive(true)

        let url = FileManager.default.temporaryDirectory.appendingPathComponent("req-\(UUID().uuidString).m4a")
        let settings: [String: Any] = [
            AVFormatIDKey: Int(kAudioFormatMPEG4AAC),
            AVSampleRateKey: 16_000,      // 16 kHz mono is plenty for speech (RESEARCH_FACTS)
            AVNumberOfChannelsKey: 1,
            AVEncoderAudioQualityKey: AVAudioQuality.medium.rawValue
        ]
        let r = try AVAudioRecorder(url: url, settings: settings)
        r.isMeteringEnabled = true
        r.delegate = self
        // Hard cap so a stuck recorder can't run forever. False = could not start (e.g. during a call).
        guard r.record(forDuration: maxDuration) else {
            try? FileManager.default.removeItem(at: url)
            try? session.setActive(false, options: .notifyOthersOnDeactivation)
            throw CocoaError(.featureUnsupported)
        }
        self.recorder = r
        self.fileURL = url
        self.stopRequested = false
        self.isRecording = true
        self.elapsed = 0
        startMetering()
    }

    /// Stops and returns the recorded file URL (for upload), or nil if nothing is pending (never
    /// started, or already handed over by `onAutoStop`). The caller owns the file afterwards.
    @discardableResult
    func stop() -> URL? {
        stopRequested = true
        recorder?.stop()
        recorder = nil
        teardown()
        let url = fileURL
        fileURL = nil
        return url
    }

    func cancel() {
        if let url = stop() { try? FileManager.default.removeItem(at: url) }
    }

    private func teardown() {
        meterTimer?.invalidate(); meterTimer = nil
        isRecording = false
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
    }

    /// The delegate said the recording finished and the app did not ask for it: the cap (or a
    /// failure) ended it. Hand the clip over exactly as `stop()` would have.
    private func finishedWithoutStopRequest(successfully flag: Bool) {
        let reason = RecorderStopReason.classify(didFinishSuccessfully: flag, stopRequestedByApp: stopRequested)
        guard reason.isAutoStop else { return }     // stop()/cancel() already handled this finish
        stopRequested = true                        // a later stop() must not report it again
        recorder = nil
        teardown()
        let url = fileURL
        fileURL = nil
        if reason == .failed, let url {
            try? FileManager.default.removeItem(at: url)
            onAutoStop?(nil)
        } else {
            onAutoStop?(url)
        }
    }

    private func startMetering() {
        meterTimer = Timer.scheduledTimer(withTimeInterval: 0.05, repeats: true) { [weak self] _ in
            Task { @MainActor in
                guard let self, let r = self.recorder, r.isRecording else { return }
                r.updateMeters()
                // Convert dBFS (-160...0) to a 0...1 level with a floor.
                let power = r.averagePower(forChannel: 0)
                let normalized = max(0, (power + 50) / 50)
                self.level = min(1, normalized)
                self.elapsed = r.currentTime
            }
        }
    }
}

extension AudioRecorder: AVAudioRecorderDelegate {
    nonisolated func audioRecorderDidFinishRecording(_ recorder: AVAudioRecorder, successfully flag: Bool) {
        Task { @MainActor in
            self.finishedWithoutStopRequest(successfully: flag)
        }
    }

    nonisolated func audioRecorderEncodeErrorDidOccur(_ recorder: AVAudioRecorder, error: (any Error)?) {
        Task { @MainActor in
            self.finishedWithoutStopRequest(successfully: false)
        }
    }
}
