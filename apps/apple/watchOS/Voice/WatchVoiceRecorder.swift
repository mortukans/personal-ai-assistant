import Foundation
import AVFoundation
import AssistantKit

/// The on-disk format the watch recorder ended up using. AAC is preferred (small upload); Linear
/// PCM is the one-shot fallback when the AAC encoder cannot start on this watch (BUILD_SPEC §13).
enum WatchAudioFormat: Sendable, Equatable {
    case aac
    case pcm

    var fileExtension: String {
        switch self {
        case .aac: return "m4a"
        case .pcm: return "wav"
        }
    }

    /// Multipart content type for `POST /v1/audio/transcriptions`; the backend accepts both.
    var contentType: String {
        switch self {
        case .aac: return "audio/m4a"
        case .pcm: return "audio/wav"
        }
    }

    var settings: [String: Any] {
        switch self {
        case .aac:
            return [
                AVFormatIDKey: Int(kAudioFormatMPEG4AAC),
                AVSampleRateKey: 16_000,
                AVNumberOfChannelsKey: 1,
                AVEncoderAudioQualityKey: AVAudioQuality.medium.rawValue
            ]
        case .pcm:
            return [
                AVFormatIDKey: Int(kAudioFormatLinearPCM),
                AVSampleRateKey: 16_000,
                AVNumberOfChannelsKey: 1,
                AVLinearPCMBitDepthKey: 16,
                AVLinearPCMIsFloatKey: false,
                AVLinearPCMIsBigEndianKey: false
            ]
        }
    }
}

enum WatchRecorderError: Error {
    case cannotStart(WatchAudioFormat)
}

/// Push-to-talk recorder for the watch. Uses AVAudioRecorder with a HARD duration cap (watchOS is
/// foreground-first; never promise continuous listening). Writes AAC/m4a for upload, falling back
/// once to Linear PCM 16 kHz mono 16-bit (`.wav`) if the AAC recorder cannot start.
///
/// Auto-stop (BUILD_SPEC §13): when the cap ends the recording on its own, `onAutoStop` fires with
/// the clip (or nil on failure) so the view-model continues to transcription exactly as after a
/// manual stop. `stop()`/`cancel()` set `stopRequested` first so their own delegate callback is
/// classified `.manual` by `RecorderStopReason` and not reported again.
///
/// Alternative: `presentAudioRecorderController(withOutputURL:preset:options:)` (see
/// AudioRecorderControllerPresenter.swift). We default to AVAudioRecorder here because it works
/// cleanly from the SwiftUI lifecycle and gives us metering for the waveform.
@MainActor
final class WatchVoiceRecorder: NSObject, ObservableObject {
    @Published private(set) var isRecording = false
    @Published private(set) var level: Float = 0
    @Published private(set) var elapsed: TimeInterval = 0

    /// Fired on the main actor when the recording ended without `stop()`/`cancel()`.
    var onAutoStop: (@MainActor (URL?) -> Void)?

    private var recorder: AVAudioRecorder?
    private var timer: Timer?
    private var stopRequested = false
    private(set) var fileURL: URL?
    /// The format of the current/last clip; `contentType` is what the upload must declare.
    private(set) var format: WatchAudioFormat = .aac
    var contentType: String { format.contentType }
    let maxDuration: TimeInterval

    init(maxDuration: TimeInterval = 15) { self.maxDuration = maxDuration }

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
            AVAudioApplication.requestRecordPermission { cont.resume(returning: $0 ? .granted : .denied) }
        }
    }

    func start() throws {
        let session = AVAudioSession.sharedInstance()
        try session.setCategory(.playAndRecord, mode: .spokenAudio)
        try session.setActive(true)
        do {
            try begin(.aac)
        } catch {
            // One retry with Linear PCM; if that fails too the error propagates to the UI.
            try begin(.pcm)
        }
        stopRequested = false
        isRecording = true
        elapsed = 0
        timer = Timer.scheduledTimer(withTimeInterval: 0.08, repeats: true) { [weak self] _ in
            Task { @MainActor in
                guard let self, let r = self.recorder, r.isRecording else { return }
                r.updateMeters()
                self.level = min(1, max(0, (r.averagePower(forChannel: 0) + 50) / 50))
                self.elapsed = r.currentTime
            }
        }
    }

    private func begin(_ format: WatchAudioFormat) throws {
        let url = FileManager.default.temporaryDirectory
            .appendingPathComponent("watch-\(UUID().uuidString).\(format.fileExtension)")
        let r = try AVAudioRecorder(url: url, settings: format.settings)
        r.isMeteringEnabled = true
        guard r.record(forDuration: maxDuration) else {
            try? FileManager.default.removeItem(at: url)
            throw WatchRecorderError.cannotStart(format)
        }
        r.delegate = self
        recorder = r
        fileURL = url
        self.format = format
    }

    /// Stops and returns the clip URL, or nil if nothing is pending (never started, or already
    /// handed over by `onAutoStop`). The caller owns the file afterwards.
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
        timer?.invalidate(); timer = nil
        isRecording = false
        try? AVAudioSession.sharedInstance().setActive(false)
    }

    private func finishedWithoutStopRequest(successfully flag: Bool) {
        let reason = RecorderStopReason.classify(didFinishSuccessfully: flag, stopRequestedByApp: stopRequested)
        guard reason.isAutoStop else { return }     // stop()/cancel() already handled this finish
        stopRequested = true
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
}

extension WatchVoiceRecorder: AVAudioRecorderDelegate {
    nonisolated func audioRecorderDidFinishRecording(_ r: AVAudioRecorder, successfully flag: Bool) {
        Task { @MainActor in self.finishedWithoutStopRequest(successfully: flag) }
    }

    nonisolated func audioRecorderEncodeErrorDidOccur(_ r: AVAudioRecorder, error: (any Error)?) {
        Task { @MainActor in self.finishedWithoutStopRequest(successfully: false) }
    }
}
