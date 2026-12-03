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
        return relative.localizedString(for: date, relativeTo: Date())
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
