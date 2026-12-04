import Foundation

/// The watch push-to-talk screen, as a pure state machine (BUILD_SPEC §13 voice):
///
///   idle → recording → transcribing → confirmTranscript → sending → answer | proposedTask
///   proposedTask → creatingTask → taskCreated
///
/// Nothing is auto-submitted: the transcript waits for **Confirm / Retry**, a proposed task waits
/// for **Run / Cancel**. Offline/error phases are honest terminal-ish states (WATCH-02: never claim
/// success). The view-model owns the side effects (recorder, API, haptics, TTS) and feeds events
/// here; the reducer is unit-tested on the host.
public enum WatchMicPhase: Equatable, Sendable {
    case idle
    case recording
    case transcribing
    /// The transcript, shown for review before anything is sent.
    case confirmTranscript(String)
    /// `POST /v1/assistant/turns` in flight.
    case sending
    /// The assistant answered; the text is shown and spoken (mute respected).
    case answer(String)
    /// The assistant proposed a task; the user must Run or Cancel.
    case proposedTask(ProposedTask)
    /// `POST /v1/tasks` in flight.
    case creatingTask
    /// The server confirmed the task; carries the 8-char id prefix shown on the wrist.
    case taskCreated(String)
    case offline
    case denied
    case error(String)

    /// Whether the mic button may start a new recording from this phase.
    public var canStartRecording: Bool {
        switch self {
        case .idle, .answer, .taskCreated, .offline, .error: return true
        case .recording, .transcribing, .confirmTranscript, .sending, .proposedTask,
             .creatingTask, .denied: return false
        }
    }
}

/// A failure the view-model observed while talking to the backend.
public enum WatchMicFailure: Equatable, Sendable {
    /// No network path on the device (`APIError.offline`): nothing was sent.
    case offline
    /// Anything else, already reduced to user-facing copy.
    case message(String)
}

/// Events the view-model feeds into `WatchMicFlow.reduce`.
public enum WatchMicEvent: Equatable, Sendable {
    case recordingStarted
    case permissionDenied
    /// The recorder could not start (mic unavailable); carries user-facing copy.
    case recorderFailed(String)
    /// The user tapped stop while recording.
    case stopRequested
    /// The cap ended the recording. `hasClip` is false when the recorder finished unsuccessfully.
    case autoStopped(hasClip: Bool)
    case transcribed(String)
    /// User confirmed the transcript → send it as an assistant turn.
    case confirm
    /// User discarded the transcript → back to idle.
    case retry
    case turnAnswered(String)
    case turnProposedTask(ProposedTask)
    /// User confirmed the proposed task → create it.
    case run
    case cancelProposal
    /// The server confirmed the task; carries the full task id.
    case taskCreated(String)
    /// A network/API failure in any in-flight phase.
    case failed(WatchMicFailure)
    case reset
}

public enum WatchMicFlow {
    public static let emptyTranscriptMessage = "Nothing was heard. Try again."
    public static let noClipMessage = "Nothing was recorded. Try again."
    public static let emptyReplyMessage = "The assistant returned no answer."

    public static func reduce(_ phase: WatchMicPhase, _ event: WatchMicEvent) -> WatchMicPhase {
        switch (phase, event) {
        // Global events: valid from any phase.
        case (_, .reset):
            return .idle
        case (_, .permissionDenied):
            return .denied
        case (_, .recorderFailed(let message)):
            return .error(message)
        case (_, .failed(.offline)):
            return .offline
        case (_, .failed(.message(let message))):
            return .error(message)

        // Starting a recording is allowed only from a resting phase.
        case (let p, .recordingStarted) where p.canStartRecording:
            return .recording

        // Recording ends either by the user or by the cap — both continue to transcription.
        case (.recording, .stopRequested):
            return .transcribing
        case (.recording, .autoStopped(hasClip: true)):
            return .transcribing
        case (.recording, .autoStopped(hasClip: false)):
            return .error(noClipMessage)

        case (.transcribing, .transcribed(let text)):
            let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
            return trimmed.isEmpty ? .error(emptyTranscriptMessage) : .confirmTranscript(trimmed)

        case (.confirmTranscript, .confirm):
            return .sending
        case (.confirmTranscript, .retry):
            return .idle

        case (.sending, .turnAnswered(let text)):
            let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
            return trimmed.isEmpty ? .error(emptyReplyMessage) : .answer(trimmed)
        case (.sending, .turnProposedTask(let proposed)):
            return .proposedTask(proposed)

        case (.proposedTask, .run):
            return .creatingTask
        case (.proposedTask, .cancelProposal):
            return .idle

        case (.creatingTask, .taskCreated(let id)):
            return .taskCreated(String(id.prefix(8)))

        // Anything else is a stale/duplicate event (e.g. a second stop after an auto-stop): ignore.
        default:
            return phase
        }
    }
}
