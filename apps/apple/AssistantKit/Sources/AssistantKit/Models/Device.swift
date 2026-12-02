import Foundation

/// A paired device. Matches openapi `Device`.
public struct Device: Codable, Sendable, Identifiable, Hashable {
    public enum Kind: String, Codable, Sendable, Hashable {
        case iphone, watch
    }

    public let id: String
    public let type: Kind
    public let name: String
    public let lastSeenAt: Date?
    public let revokedAt: Date?

    enum CodingKeys: String, CodingKey {
        case id, type, name
        case lastSeenAt = "last_seen_at"
        case revokedAt = "revoked_at"
    }

    public init(id: String, type: Kind, name: String, lastSeenAt: Date?, revokedAt: Date?) {
        self.id = id; self.type = type; self.name = name
        self.lastSeenAt = lastSeenAt; self.revokedAt = revokedAt
    }

    public var isActive: Bool { revokedAt == nil }
}
