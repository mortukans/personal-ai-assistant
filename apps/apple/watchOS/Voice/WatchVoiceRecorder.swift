import Foundation
import AVFoundation
import AssistantKit

/// Push-to-talk recorder for the watch. Uses AVAudioRecorder with a HARD duration cap (watchOS is
/// foreground-first; never promise continuous listening). Writes AAC/m4a for upload.
///
/// Alternative: `presentAudioRecorderController(withOutputURL:preset:options:)` (see
/// AudioRecorderControllerPresenter.swift). We default to AVAudioRecorder here because it works
/// cleanly from the SwiftUI lifecycle and gives us metering for the waveform.
@MainActor
final class WatchVoiceRecorder: NSObject, ObservableObject {
    @Published private(set) var isRecording = false
    @Published private(set) var level: Float = 0
    @Published private(set) var elapsed: TimeInterval = 0

    private var recorder: AVAudioRecorder?
    private var timer: Timer?
    private(set) var fileURL: URL?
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
        let url = FileManager.default.temporaryDirectory.appendingPathComponent("watch-\(UUID().uuidString).m4a")
        let settings: [String: Any] = [
            AVFormatIDKey: Int(kAudioFormatMPEG4AAC),
            AVSampleRateKey: 16_000,
            AVNumberOfChannelsKey: 1,
            AVEncoderAudioQualityKey: AVAudioQuality.medium.rawValue
        ]
        let r = try AVAudioRecorder(url: url, settings: settings)
        r.isMeteringEnabled = true
        r.delegate = self
        r.record(forDuration: maxDuration)
        recorder = r; fileURL = url; isRecording = true; elapsed = 0
        timer = Timer.scheduledTimer(withTimeInterval: 0.08, repeats: true) { [weak self] _ in
            Task { @MainActor in
                guard let self, let r = self.recorder, r.isRecording else { return }
                r.updateMeters()
                self.level = min(1, max(0, (r.averagePower(forChannel: 0) + 50) / 50))
                self.elapsed = r.currentTime
            }
        }
    }

    @discardableResult
    func stop() -> URL? {
        recorder?.stop(); timer?.invalidate(); timer = nil; isRecording = false
        try? AVAudioSession.sharedInstance().setActive(false)
        return fileURL
    }

    func cancel() {
        _ = stop()
        if let fileURL { try? FileManager.default.removeItem(at: fileURL) }
        fileURL = nil
    }
}

extension WatchVoiceRecorder: AVAudioRecorderDelegate {
    nonisolated func audioRecorderDidFinishRecording(_ r: AVAudioRecorder, successfully flag: Bool) {
        Task { @MainActor in self.isRecording = false; self.timer?.invalidate(); self.timer = nil }
    }
}
