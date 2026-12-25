import SwiftUI
import AssistantKit

enum Format {
    nonisolated(unsafe) static let relative: RelativeDateTimeFormatter = {
        let f = RelativeDateTimeFormatter()
        f.unitsStyle = .abbreviated
        return f
    }()

    static func ago(_ date: Date?) -> String {
        guard let date else { return "—" }
        // Something that just happened is "1s ago", never "in 0s" (or in the future when clocks differ).
        return relative.localizedString(for: date, relativeTo: max(Date(), date.addingTimeInterval(1)))
    }
}

extension TaskState {
    var displayName: String {
        switch self {
        case .created: return "Created"
        case .validated: return "Validated"
        case .queued: return "Queued"
        case .claimed: return "Claimed"
        case .running: return "Running"
        case .awaitingApproval: return "Awaiting approval"
        case .completed: return "Completed"
        case .failed: return "Failed"
        case .canceled: return "Canceled"
        case .expired: return "Expired"
        }
    }

    var tint: Color {
        switch lifecycle {
        case .drafted: return .gray
        case .submitted: return .blue
        case .executing: return .orange
        case .succeeded: return .green
        case .failed: return .red
        }
    }

    var systemImage: String {
        switch lifecycle {
        case .drafted: return "pencil"
        case .submitted: return "paperplane"
        case .executing: return "gearshape.2"
        case .succeeded: return "checkmark.seal"
        case .failed: return "xmark.octagon"
        }
    }
}

extension Capability {
    var displayName: String {
        switch self {
        case .readRepo: return "Read repository"
        case .editBranch: return "Edit on a branch"
        case .runTests: return "Run tests"
        case .runBuild: return "Run build"
        case .formatCode: return "Format code"
        case .gitCommit: return "Git commit"
        case .gitPush: return "Git push"
        case .networkAccess: return "Network access"
        }
    }

    /// One-line explanation for the composer. git_commit/git_push are flagged as needing approval
    /// (BUILD_SPEC §2/§11); the client never implies they are auto-granted.
    var composerNote: String {
        switch self {
        case .readRepo: return "Required for any coding task."
        case .editBranch: return "Edits are kept as the uploaded patch on a per-attempt branch."
        case .runTests: return "Allowlisted test commands only; output is uploaded as a log."
        case .runBuild: return "Allowlisted build commands only."
        case .formatCode: return "Runs the project's formatter."
        case .gitCommit: return "Needs approval. Commits stay on the PC; nothing is pushed."
        case .gitPush: return "Needs a fresh approval each time: the worker pauses and asks before pushing (git_commit too)."
        case .networkAccess: return "Lets the worker reach the network during the task."
        }
    }
}

extension RiskClass {
    var displayName: String {
        switch self {
        case .readOnly: return "Read-only"
        case .workspaceEdit: return "Workspace edit"
        case .localTest: return "Local test"
        case .networkAccess: return "Network access"
        case .gitWrite: return "Git write"
        case .externalSend: return "External send"
        case .destructive: return "Destructive"
        }
    }

    var tint: Color {
        switch self {
        case .readOnly, .workspaceEdit, .localTest: return .blue
        case .networkAccess: return .teal
        case .gitWrite: return .orange
        case .externalSend: return .pink
        case .destructive: return .red
        }
    }
}
