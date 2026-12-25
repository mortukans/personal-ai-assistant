import Foundation

/// Canonical task state machine. Raw values MUST match BUILD_SPEC §2 and openapi `TaskState`.
public enum TaskState: String, Codable, Sendable, CaseIterable, Hashable {
    case created
    case validated
    case queued
    case claimed
    case running
    case awaitingApproval = "awaiting_approval"
    case completed
    case failed
    case canceled
    case expired

    /// A terminal state is one the server will not transition out of.
    public var isTerminal: Bool {
        switch self {
        case .completed, .failed, .canceled, .expired: return true
        default: return false
        }
    }

    /// Coarse lifecycle bucket used by the UI to avoid presenting speculative progress
    /// as a completed system action (BUILD_SPEC §0 "No false success").
    public enum Lifecycle: String, Sendable {
        case drafted      // local-only, not yet accepted by the server
        case submitted    // server acknowledged (created/validated/queued)
        case executing    // claimed/running/awaiting_approval
        case succeeded     // completed
        case failed        // failed/canceled/expired
    }

    public var lifecycle: Lifecycle {
        switch self {
        case .created, .validated, .queued: return .submitted
        case .claimed, .running, .awaitingApproval: return .executing
        case .completed: return .succeeded
        case .failed, .canceled, .expired: return .failed
        }
    }
}

/// Task types. Raw values match openapi `TaskCreate.task_type`.
public enum TaskType: String, Codable, Sendable, Hashable {
    case codingRequest = "coding.request"
    case assistantQuery = "assistant.query"
}

/// Capabilities requested per task; granted by backend policy. Raw values match openapi `Capability`.
public enum Capability: String, Codable, Sendable, CaseIterable, Hashable {
    case readRepo = "read_repo"
    case editBranch = "edit_branch"
    case runTests = "run_tests"
    case runBuild = "run_build"
    case formatCode = "format_code"
    case gitCommit = "git_commit"
    case gitPush = "git_push"
    case networkAccess = "network_access"

    /// Capability → risk mapping from BUILD_SPEC §2. git_push is git_write but requires a FRESH
    /// approval (enforced server-side; surfaced in the UI copy, never auto-granted).
    public var riskClass: RiskClass {
        switch self {
        case .readRepo: return .readOnly
        case .editBranch, .formatCode: return .workspaceEdit
        case .runTests, .runBuild: return .localTest
        case .networkAccess: return .networkAccess
        case .gitCommit, .gitPush: return .gitWrite
        }
    }

    public var requiresFreshApproval: Bool { self == .gitPush }
}

/// Risk classes in ascending order. Raw values match openapi `RiskClass`.
public enum RiskClass: String, Codable, Sendable, CaseIterable, Comparable, Hashable {
    case readOnly = "read_only"
    case workspaceEdit = "workspace_edit"
    case localTest = "local_test"
    case networkAccess = "network_access"
    case gitWrite = "git_write"
    case externalSend = "external_send"
    case destructive

    private var order: Int { Self.allCases.firstIndex(of: self) ?? 0 }
    public static func < (lhs: RiskClass, rhs: RiskClass) -> Bool { lhs.order < rhs.order }

    public var isSensitive: Bool { self >= .gitWrite }
}

/// Event types (dot-namespaced). Matches the event-envelope schema enum. Kept as a String-backed
/// type with an `unknown` escape hatch so a new server event never crashes an older client.
/// `Event` encodes/decodes the raw string directly, so EventType itself needs only RawRepresentable.
public enum EventType: RawRepresentable, Sendable, Hashable {
    case created, validated, queued, claimed, started, progress
    case analyzing, modifying, testRunCompleted, awaitingApproval, approvalDecided
    case diffReady, completed, failed, canceled
    case unknown(String)

    public init(rawValue: String) {
        switch rawValue {
        case "task.created": self = .created
        case "task.validated": self = .validated
        case "task.queued": self = .queued
        case "task.claimed": self = .claimed
        case "task.started": self = .started
        case "task.progress": self = .progress
        case "task.analyzing": self = .analyzing
        case "task.modifying": self = .modifying
        case "task.test_run.completed": self = .testRunCompleted
        case "task.awaiting_approval": self = .awaitingApproval
        case "task.approval.decided": self = .approvalDecided
        case "task.diff.ready": self = .diffReady
        case "task.completed": self = .completed
        case "task.failed": self = .failed
        case "task.canceled": self = .canceled
        default: self = .unknown(rawValue)
        }
    }

    public var rawValue: String {
        switch self {
        case .created: return "task.created"
        case .validated: return "task.validated"
        case .queued: return "task.queued"
        case .claimed: return "task.claimed"
        case .started: return "task.started"
        case .progress: return "task.progress"
        case .analyzing: return "task.analyzing"
        case .modifying: return "task.modifying"
        case .testRunCompleted: return "task.test_run.completed"
        case .awaitingApproval: return "task.awaiting_approval"
        case .approvalDecided: return "task.approval.decided"
        case .diffReady: return "task.diff.ready"
        case .completed: return "task.completed"
        case .failed: return "task.failed"
        case .canceled: return "task.canceled"
        case .unknown(let s): return s
        }
    }
}

/// Approval decision. Matches openapi `decision` enum.
extension EventType {
    /// Whether the task's state (and so its detail: approval, result, branch) changed with this event.
    public var changesTaskState: Bool {
        switch self {
        case .validated, .queued, .claimed, .started, .awaitingApproval, .approvalDecided,
             .completed, .failed, .canceled:
            return true
        case .created, .progress, .analyzing, .modifying, .testRunCompleted, .diffReady, .unknown:
            return false
        }
    }
}

public enum ApprovalDecision: String, Codable, Sendable, Hashable {
    case approved
    case rejected
}
