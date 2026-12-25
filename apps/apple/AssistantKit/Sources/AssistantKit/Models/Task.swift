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

    /// The body to send when the user taps Create again. If nothing was edited since `previous`, its
    /// `client_request_id` is kept: after a lost reply or a timeout the server may already have the
    /// task, and a new id would run the same work twice.
    public func retrying(_ previous: TaskCreate?) -> TaskCreate {
        guard let previous else { return self }
        let same = TaskCreate(clientRequestId: previous.clientRequestId, projectId: projectId, workerId: workerId,
                              taskType: taskType, instruction: instruction,
                              requestedCapabilities: requestedCapabilities,
                              maxRuntimeSeconds: maxRuntimeSeconds, requiresReview: requiresReview)
        return same == previous ? previous : self
    }

    /// Build the `POST /v1/tasks` body from an assistant-proposed task once the user confirmed it
    /// (BUILD_SPEC §13). The client mints its OWN `client_request_id` (fresh UUID by default); the
    /// turn's id is never reused. `workerId` is optional: the backend binds a project task to the
    /// project's worker, so callers that know it may pass it, others leave it nil.
    public init(from proposed: ProposedTask,
                clientRequestId: String = UUID().uuidString.lowercased(),
                workerId: String? = nil) {
        self.init(clientRequestId: clientRequestId,
                  projectId: proposed.projectId,
                  workerId: workerId,
                  taskType: proposed.taskType,
                  instruction: proposed.instruction,
                  requestedCapabilities: proposed.requestedCapabilities,
                  maxRuntimeSeconds: proposed.maxRuntimeSeconds,
                  requiresReview: proposed.requiresReview)
    }
}

/// Response for `GET /v1/tasks/{id}`. Matches openapi `TaskDetail` (Task + extras).
public struct TaskDetail: Codable, Sendable, Identifiable, Hashable {
    public let task: AssistantTask
    public let latestSequence: Int?
    public let result: CodingResult?
    public let pendingApproval: Approval?
    /// The most recently created approval of the task, decided or not (BUILD_SPEC §13). Lets the
    /// detail screen say "push approved/rejected at …" after the decision, when `pendingApproval`
    /// is already nil. `nil` from an older backend.
    public let lastApproval: Approval?
    public let branch: String?
    /// Metadata for the task's uploaded artifacts (diff, logs). Empty when absent (older backend).
    public let artifacts: [ArtifactMeta]
    /// The user's runtime cap / review flag as submitted. Decoded when present so Retry can
    /// re-submit faithfully; `nil` otherwise.
    /// VERIFY: the openapi `TaskDetail` (and the backend `TaskDetailOut`) do not currently return
    /// these two fields — only `ClaimedTask` does — so callers must fall back to the contract
    /// defaults (1800 s / true) when nil.
    public let maxRuntimeSeconds: Int?
    public let requiresReview: Bool?

    public var id: String { task.id }

    /// The uploaded patch, identified by kind (never by a name prefix). Nil when the worker had
    /// nothing to upload or the upload failed (the result's `error` then says so).
    public var diffArtifact: ArtifactMeta? { artifacts.first { $0.kind == .diff } }
    /// Command-output logs, in upload order.
    public var logArtifacts: [ArtifactMeta] { artifacts.filter { $0.kind == .log } }

    // TaskDetail is allOf(Task, {latest_sequence,...}) — flat JSON, so decode both from the same container.
    public init(from decoder: Decoder) throws {
        self.task = try AssistantTask(from: decoder)
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.latestSequence = try c.decodeIfPresent(Int.self, forKey: .latestSequence)
        self.result = try c.decodeIfPresent(CodingResult.self, forKey: .result)
        self.pendingApproval = try c.decodeIfPresent(Approval.self, forKey: .pendingApproval)
        self.lastApproval = try c.decodeIfPresent(Approval.self, forKey: .lastApproval)
        self.branch = try c.decodeIfPresent(String.self, forKey: .branch)
        self.artifacts = try c.decodeIfPresent([ArtifactMeta].self, forKey: .artifacts) ?? []
        self.maxRuntimeSeconds = try c.decodeIfPresent(Int.self, forKey: .maxRuntimeSeconds)
        self.requiresReview = try c.decodeIfPresent(Bool.self, forKey: .requiresReview)
    }

    public func encode(to encoder: Encoder) throws {
        try task.encode(to: encoder)
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encodeIfPresent(latestSequence, forKey: .latestSequence)
        try c.encodeIfPresent(result, forKey: .result)
        try c.encodeIfPresent(pendingApproval, forKey: .pendingApproval)
        try c.encodeIfPresent(lastApproval, forKey: .lastApproval)
        try c.encodeIfPresent(branch, forKey: .branch)
        try c.encode(artifacts, forKey: .artifacts)
        try c.encodeIfPresent(maxRuntimeSeconds, forKey: .maxRuntimeSeconds)
        try c.encodeIfPresent(requiresReview, forKey: .requiresReview)
    }

    enum CodingKeys: String, CodingKey {
        case latestSequence = "latest_sequence"
        case result
        case pendingApproval = "pending_approval"
        case lastApproval = "last_approval"
        case branch
        case artifacts
        case maxRuntimeSeconds = "max_runtime_seconds"
        case requiresReview = "requires_review"
    }

    public init(task: AssistantTask, latestSequence: Int?, result: CodingResult?,
                pendingApproval: Approval?, branch: String?, artifacts: [ArtifactMeta] = [],
                maxRuntimeSeconds: Int? = nil, requiresReview: Bool? = nil,
                lastApproval: Approval? = nil) {
        self.task = task; self.latestSequence = latestSequence; self.result = result
        self.pendingApproval = pendingApproval; self.lastApproval = lastApproval
        self.branch = branch; self.artifacts = artifacts
        self.maxRuntimeSeconds = maxRuntimeSeconds; self.requiresReview = requiresReview
    }
}
