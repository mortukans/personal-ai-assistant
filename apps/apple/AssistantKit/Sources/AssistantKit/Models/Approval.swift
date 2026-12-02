import Foundation

/// A scoped, time-limited approval for a specific external effect. Matches openapi `Approval`
/// and contracts/schemas/approval.schema.json. Safe default = DENY ON EXPIRY.
public struct Approval: Codable, Sendable, Identifiable, Hashable {
    public let id: String
    public let taskId: String
    public let actionSummary: String
    public let actionHash: String
    public let riskLevel: RiskClass
    public let expiresAt: Date
    public let nonce: String
    public let decision: ApprovalDecision?
    public let decidedAt: Date?
    public let decidedBy: String?

    enum CodingKeys: String, CodingKey {
        case id
        case taskId = "task_id"
        case actionSummary = "action_summary"
        case actionHash = "action_hash"
        case riskLevel = "risk_level"
        case expiresAt = "expires_at"
        case nonce
        case decision
        case decidedAt = "decided_at"
        case decidedBy = "decided_by"
    }

    public init(id: String, taskId: String, actionSummary: String, actionHash: String,
                riskLevel: RiskClass, expiresAt: Date, nonce: String, decision: ApprovalDecision? = nil,
                decidedAt: Date? = nil, decidedBy: String? = nil) {
        self.id = id; self.taskId = taskId; self.actionSummary = actionSummary
        self.actionHash = actionHash; self.riskLevel = riskLevel; self.expiresAt = expiresAt
        self.nonce = nonce; self.decision = decision; self.decidedAt = decidedAt; self.decidedBy = decidedBy
    }

    public var isDecided: Bool { decision != nil }

    /// Expiry is evaluated against a caller-supplied clock so the UI and tests stay deterministic.
    public func isExpired(asOf now: Date = Date()) -> Bool { now >= expiresAt }

    /// An approval is actionable only while undecided AND unexpired (deny-on-expiry).
    public func isActionable(asOf now: Date = Date()) -> Bool { !isDecided && !isExpired(asOf: now) }

    public func secondsRemaining(asOf now: Date = Date()) -> TimeInterval {
        max(0, expiresAt.timeIntervalSince(now))
    }
}

/// Request body for `POST /v1/approvals/{id}/decision`.
public struct ApprovalDecisionRequest: Codable, Sendable, Hashable {
    public let decision: ApprovalDecision
    public let nonce: String
    public init(decision: ApprovalDecision, nonce: String) {
        self.decision = decision; self.nonce = nonce
    }
}
