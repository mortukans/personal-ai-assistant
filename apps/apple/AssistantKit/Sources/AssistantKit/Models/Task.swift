import Foundation

/// A task. Field names use CodingKeys to map snake_case JSON → camelCase Swift.
/// Matches openapi `Task`.
public struct AssistantTask: Codable, Sendable, Identifiable, Hashable {
    public let id: String
    public let taskType: TaskType
    public let state: TaskState
    public let projectId: String?
    public let workerId: String?
    public let instruction: String
    public let requestedCapabilities: [Capability]
    public let createdAt: Date
    public let updatedAt: Date

    enum CodingKeys: String, CodingKey {
        case id
        case taskType = "task_type"
        case state
        case projectId = "project_id"
        case workerId = "worker_id"
        case instruction
        case requestedCapabilities = "requested_capabilities"
        case createdAt = "created_at"
        case updatedAt = "updated_at"
    }

    public init(id: String, taskType: TaskType, state: TaskState, projectId: String?,
                workerId: String?, instruction: String, requestedCapabilities: [Capability],
                createdAt: Date, updatedAt: Date) {
        self.id = id; self.taskType = taskType; self.state = state
        self.projectId = projectId; self.workerId = workerId; self.instruction = instruction
        self.requestedCapabilities = requestedCapabilities
        self.createdAt = createdAt; self.updatedAt = updatedAt
    }

    /// Highest risk among requested capabilities — surfaced in the list/detail UI.
    public var peakRisk: RiskClass {
        requestedCapabilities.map(\.riskClass).max() ?? .readOnly
    }
}

/// Request body for `POST /v1/tasks`. Matches openapi `TaskCreate`.
public struct TaskCreate: Codable, Sendable, Hashable {
    public let clientRequestId: String
    public let projectId: String?
    public let workerId: String?
    public let taskType: TaskType
    public let instruction: String
    public let requestedCapabilities: [Capability]
    public let maxRuntimeSeconds: Int
    public let requiresReview: Bool

    enum CodingKeys: String, CodingKey {
        case clientRequestId = "client_request_id"
        case projectId = "project_id"
        case workerId = "worker_id"
        case taskType = "task_type"
        case instruction
        case requestedCapabilities = "requested_capabilities"
        case maxRuntimeSeconds = "max_runtime_seconds"
        case requiresReview = "requires_review"
    }

    public init(clientRequestId: String = UUID().uuidString.lowercased(),
                projectId: String? = nil,
                workerId: String? = nil,
                taskType: TaskType,
                instruction: String,
                requestedCapabilities: [Capability] = [],
                maxRuntimeSeconds: Int = 1800,
                requiresReview: Bool = true) {
        self.clientRequestId = clientRequestId
        self.projectId = projectId
        self.workerId = workerId
        self.taskType = taskType
        self.instruction = instruction
        self.requestedCapabilities = requestedCapabilities
        self.maxRuntimeSeconds = maxRuntimeSeconds
        self.requiresReview = requiresReview
    }
}

/// Response for `GET /v1/tasks/{id}`. Matches openapi `TaskDetail` (Task + extras).
public struct TaskDetail: Codable, Sendable, Identifiable, Hashable {
    public let task: AssistantTask
    public let latestSequence: Int?
    public let result: CodingResult?
    public let pendingApproval: Approval?
    public let branch: String?

    public var id: String { task.id }

    // TaskDetail is allOf(Task, {latest_sequence,...}) — flat JSON, so decode both from the same container.
    public init(from decoder: Decoder) throws {
        self.task = try AssistantTask(from: decoder)
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.latestSequence = try c.decodeIfPresent(Int.self, forKey: .latestSequence)
        self.result = try c.decodeIfPresent(CodingResult.self, forKey: .result)
        self.pendingApproval = try c.decodeIfPresent(Approval.self, forKey: .pendingApproval)
        self.branch = try c.decodeIfPresent(String.self, forKey: .branch)
    }

    public func encode(to encoder: Encoder) throws {
        try task.encode(to: encoder)
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encodeIfPresent(latestSequence, forKey: .latestSequence)
        try c.encodeIfPresent(result, forKey: .result)
        try c.encodeIfPresent(pendingApproval, forKey: .pendingApproval)
        try c.encodeIfPresent(branch, forKey: .branch)
    }

    enum CodingKeys: String, CodingKey {
        case latestSequence = "latest_sequence"
        case result
        case pendingApproval = "pending_approval"
        case branch
    }

    public init(task: AssistantTask, latestSequence: Int?, result: CodingResult?,
                pendingApproval: Approval?, branch: String?) {
        self.task = task; self.latestSequence = latestSequence; self.result = result
        self.pendingApproval = pendingApproval; self.branch = branch
    }
}
