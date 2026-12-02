import Foundation

/// Server event. Matches openapi `Event` and contracts/events/event-envelope.schema.json.
public struct Event: Codable, Sendable, Identifiable, Hashable {
    public let eventId: String
    public let taskId: String
    public let sequence: Int
    public let type: EventType
    public let occurredAt: Date
    public let payload: JSONValue?
    public let visibility: String?

    public var id: String { eventId }

    enum CodingKeys: String, CodingKey {
        case eventId = "event_id"
        case taskId = "task_id"
        case sequence
        case type
        case occurredAt = "occurred_at"
        case payload
        case visibility
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.eventId = try c.decode(String.self, forKey: .eventId)
        self.taskId = try c.decode(String.self, forKey: .taskId)
        self.sequence = try c.decode(Int.self, forKey: .sequence)
        self.type = EventType(rawValue: try c.decode(String.self, forKey: .type))
        self.occurredAt = try c.decode(Date.self, forKey: .occurredAt)
        self.payload = try c.decodeIfPresent(JSONValue.self, forKey: .payload)
        self.visibility = try c.decodeIfPresent(String.self, forKey: .visibility)
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(eventId, forKey: .eventId)
        try c.encode(taskId, forKey: .taskId)
        try c.encode(sequence, forKey: .sequence)
        try c.encode(type.rawValue, forKey: .type)
        try c.encode(occurredAt, forKey: .occurredAt)
        try c.encodeIfPresent(payload, forKey: .payload)
        try c.encodeIfPresent(visibility, forKey: .visibility)
    }

    public init(eventId: String, taskId: String, sequence: Int, type: EventType,
                occurredAt: Date, payload: JSONValue?, visibility: String? = "owner") {
        self.eventId = eventId; self.taskId = taskId; self.sequence = sequence
        self.type = type; self.occurredAt = occurredAt; self.payload = payload
        self.visibility = visibility
    }

    /// Human-readable line for the status timeline. Honest wording — describes the event,
    /// never claims a system effect that the result has not confirmed.
    public var timelineLabel: String {
        switch type {
        case .created: return "Task created"
        case .validated: return "Validated by policy"
        case .queued: return "Queued for a worker"
        case .claimed: return "Claimed by worker"
        case .started: return "Execution started"
        case .progress: return "In progress"
        case .analyzing: return "Analyzing the repository"
        case .modifying: return "Editing files on the branch"
        case .testRunCompleted:
            let p = payload?["passed"]?.intValue ?? 0
            let f = payload?["failed"]?.intValue ?? 0
            return "Tests run: \(p) passed, \(f) failed"
        case .awaitingApproval: return "Awaiting your approval"
        case .approvalDecided:
            return "Approval \(payload?["decision"]?.stringValue ?? "decided")"
        case .diffReady: return "Diff ready for review"
        case .completed: return "Completed (verified)"
        case .failed: return "Failed"
        case .canceled: return "Canceled"
        case .unknown(let s): return s
        }
    }
}

/// Request body for `POST /v1/tasks/{id}/events` (worker only). Included for completeness.
public struct EventCreate: Codable, Sendable, Hashable {
    public let type: String
    public let payload: JSONValue?
    public init(type: String, payload: JSONValue? = nil) {
        self.type = type; self.payload = payload
    }
}
