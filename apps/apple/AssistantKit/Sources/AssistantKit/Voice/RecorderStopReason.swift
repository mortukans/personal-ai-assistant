import Foundation

/// Why an `AVAudioRecorder` finished. `audioRecorderDidFinishRecording` fires both when the app
/// called `stop()`/`cancel()` AND when the duration cap (`record(forDuration:)`) ended the
/// recording on its own; AVFoundation does not say which. The recorders track whether the app
/// asked for the stop and let this pure helper decide, so the rule is unit-testable on the host.
///
/// BUILD_SPEC §13: an auto-stop at the cap is handled exactly like a manual stop — the clip is
/// transcribed, never discarded.
public enum RecorderStopReason: Sendable, Equatable {
    /// The app called `stop()` or `cancel()`; the caller already has the file (or deleted it).
    case manual
    /// The cap (or the system) ended the recording and the clip is intact → continue to transcription.
    case cap
    /// The recorder ended unsuccessfully (encoder/session error) → the clip is unusable.
    case failed

    /// `didFinishSuccessfully` is the delegate's `flag`; `stopRequestedByApp` is the recorder's
    /// own flag set before it calls `AVAudioRecorder.stop()`.
    public static func classify(didFinishSuccessfully: Bool, stopRequestedByApp: Bool) -> RecorderStopReason {
        if stopRequestedByApp { return .manual }
        return didFinishSuccessfully ? .cap : .failed
    }

    /// Whether the recorder should report `onAutoStop` for this finish (anything the app did not
    /// initiate, so the view-model can continue or show an honest error).
    public var isAutoStop: Bool { self != .manual }
}
