import Foundation

/// Where an assistant turn came from. Raw values match BUILD_SPEC §13 `source`.
public enum AssistantTurnSource: String, Codable, Sendable, Hashable {
    case watch
    case phone
}

/// Request body for `POST /v1/assistant/turns` (BUILD_SPEC §13). The intent step: the server
/// answers OR proposes a task; it never creates one. Idempotent on `client_request_id`.
public struct AssistantTurnRequest: Codable, Sendable, Hashable {
    public let clientRequestId: String
    public let text: String
    public let conversationId: String?
    public let locale: String?
    public let source: AssistantTurnSource

    enum CodingKeys: String, CodingKey {
        case clientRequestId = "client_request_id"
        case text
        case conversationId = "conversation_id"
        case locale
        case source
    }

    public init(clientRequestId: String = UUID().uuidString.lowercased(),
                text: String,
                conversationId: String? = nil,
                locale: String? = nil,
                source: AssistantTurnSource) {
        self.clientRequestId = clientRequestId
        self.text = text
        self.conversationId = conversationId
        self.locale = locale
        self.source = source
    }
}

/// A task the assistant proposes from a turn. Nothing exists server-side until the human confirms
/// and the client itself calls `POST /v1/tasks` (BUILD_SPEC §13 "the human confirms before any
/// task exists"). Field names match `ProposedTask` in the contract.
public struct ProposedTask: Codable, Sendable, Hashable {
    public let taskType: TaskType
    public let projectId: String
    public let projectName: String
    public let instruction: String
    public let requestedCapabilities: [Capability]
    public let maxRuntimeSeconds: Int
    public let requiresReview: Bool
    /// Why the provider thinks this is a task (shown to the user, never acted on).
    public let reason: String?

    enum CodingKeys: String, CodingKey {
        case taskType = "task_type"
        case projectId = "project_id"
        case projectName = "project_name"
        case instruction
        case requestedCapabilities = "requested_capabilities"
        case maxRuntimeSeconds = "max_runtime_seconds"
        case requiresReview = "requires_review"
        case reason
    }

    public init(taskType: TaskType = .codingRequest, projectId: String, projectName: String,
                instruction: String, requestedCapabilities: [Capability],
                maxRuntimeSeconds: Int = 1800, requiresReview: Bool = true, reason: String? = nil) {
        self.taskType = taskType; self.projectId = projectId; self.projectName = projectName
        self.instruction = instruction; self.requestedCapabilities = requestedCapabilities
        self.maxRuntimeSeconds = maxRuntimeSeconds; self.requiresReview = requiresReview
        self.reason = reason
    }

    /// The one-line form both clients show: `"<project_name>: <instruction>"` (BUILD_SPEC §13).
    public var displayLine: String { "\(projectName): \(instruction)" }
}

/// Response of `POST /v1/assistant/turns`. Exactly one of `answerText` / `proposedTask` is
/// non-nil per the contract; clients treat "both nil" as an error, never as success.
public struct AssistantTurn: Codable, Sendable, Hashable, Identifiable {
    public let turnId: String
    public let conversationId: String
    public let answerText: String?
    public let proposedTask: ProposedTask?
    public let provider: String?
    public let model: String?

    public var id: String { turnId }

    enum CodingKeys: String, CodingKey {
        case turnId = "turn_id"
        case conversationId = "conversation_id"
        case answerText = "answer_text"
        case proposedTask = "proposed_task"
        case provider
        case model
    }

    public init(turnId: String, conversationId: String, answerText: String?,
                proposedTask: ProposedTask?, provider: String? = nil, model: String? = nil) {
        self.turnId = turnId; self.conversationId = conversationId; self.answerText = answerText
        self.proposedTask = proposedTask; self.provider = provider; self.model = model
    }
}

/// One row of `GET /v1/conversations` (newest first). Matches BUILD_SPEC §13.
public struct ConversationSummary: Codable, Sendable, Identifiable, Hashable {
    public let id: String
    public let createdAt: Date?
    public let lastMessageAt: Date?

    enum CodingKeys: String, CodingKey {
        case id
        case createdAt = "created_at"
        case lastMessageAt = "last_message_at"
    }

    public init(id: String, createdAt: Date?, lastMessageAt: Date?) {
        self.id = id; self.createdAt = createdAt; self.lastMessageAt = lastMessageAt
    }
}
