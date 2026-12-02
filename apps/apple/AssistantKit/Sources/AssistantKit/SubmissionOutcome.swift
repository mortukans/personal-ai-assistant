import Foundation

/// Result of attempting to submit something (a task, a voice request, an approval) from a client.
/// WATCH-02: when offline, the client MUST tell the user nothing was submitted — never pretend.
public enum SubmissionOutcome: Sendable, Equatable {
    case submitted(id: String)               // server acknowledged; `id` is authoritative
    case queuedLocally(clientRequestId: String) // held on-device for retry; NOT yet on the server
    case failedOffline                       // offline; nothing sent, user must retry
    case failed(message: String)             // server/validation error; nothing durable happened

    /// True only when the server truly accepted the work. The UI gates any "sent"/"running"
    /// affordance on this.
    public var isConfirmedByServer: Bool {
        if case .submitted = self { return true }
        return false
    }

    public var userMessage: String {
        switch self {
        case .submitted(let id): return "Submitted. Tracking \(id)."
        case .queuedLocally: return "Saved on this device. It will send when you're back online."
        case .failedOffline: return "You're offline — nothing was submitted. Try again when connected."
        case .failed(let m): return m
        }
    }
}

/// Pure mapper from a thrown `APIError` to a `SubmissionOutcome`. `allowLocalQueue` lets the watch
/// choose between an explicit "offline, not submitted" message (default) and a local hold-for-retry
/// queue — in both cases the user is told the truth (no silent submission).
public enum SubmissionPolicy {
    public static func outcome(forCreated id: String) -> SubmissionOutcome { .submitted(id: id) }

    public static func outcome(for error: Error, clientRequestId: String, allowLocalQueue: Bool = false) -> SubmissionOutcome {
        if let api = error as? APIError {
            switch api {
            case .offline, .transport:
                return allowLocalQueue ? .queuedLocally(clientRequestId: clientRequestId) : .failedOffline
            case .cancelled:
                return .failed(message: "Canceled before it was sent.")
            default:
                return .failed(message: api.userMessage)
            }
        }
        return .failed(message: (error as NSError).localizedDescription)
    }
}
