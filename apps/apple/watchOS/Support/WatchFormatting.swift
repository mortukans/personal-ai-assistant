import SwiftUI
import AssistantKit

/// Watch-target display helpers for model enums (the iOS target has its own copy). Kept small for
/// the watch and independent of the phone target.
extension TaskState {
    var displayName: String {
        switch self {
        case .created: return "Created"
        case .validated: return "Validated"
        case .queued: return "Queued"
        case .claimed: return "Claimed"
        case .running: return "Running"
        case .awaitingApproval: return "Approval"
        case .completed: return "Done"
        case .failed: return "Failed"
        case .canceled: return "Canceled"
        case .expired: return "Expired"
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
    var tint: Color {
        switch lifecycle {
        case .drafted: return .gray
        case .submitted: return .blue
        case .executing: return .orange
        case .succeeded: return .green
        case .failed: return .red
        }
    }
}

extension RiskClass {
    var displayName: String {
        switch self {
        case .readOnly: return "Read-only"
        case .workspaceEdit: return "Edit"
        case .localTest: return "Test"
        case .networkAccess: return "Network"
        case .gitWrite: return "Git write"
        case .externalSend: return "Send"
        case .destructive: return "Destructive"
        }
    }
    var tint: Color {
        isSensitive ? .orange : .blue
    }
}

enum WatchFormat {
    static func ago(_ date: Date?) -> String {
        guard let date else { return "—" }
        let f = RelativeDateTimeFormatter(); f.unitsStyle = .abbreviated
        return f.localizedString(for: date, relativeTo: Date())
    }
}
