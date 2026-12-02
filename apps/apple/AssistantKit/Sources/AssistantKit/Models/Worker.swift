import Foundation

/// A paired PC worker. Matches openapi `Worker`.
public struct Worker: Codable, Sendable, Identifiable, Hashable {
    public let id: String
    public let name: String
    public let platform: String
    public let capabilities: [String]
    public let lastHeartbeat: Date?
    public let online: Bool?
    public let revokedAt: Date?

    enum CodingKeys: String, CodingKey {
        case id, name, platform, capabilities, online
        case lastHeartbeat = "last_heartbeat"
        case revokedAt = "revoked_at"
    }

    public init(id: String, name: String, platform: String, capabilities: [String],
                lastHeartbeat: Date?, online: Bool?, revokedAt: Date?) {
        self.id = id; self.name = name; self.platform = platform; self.capabilities = capabilities
        self.lastHeartbeat = lastHeartbeat; self.online = online; self.revokedAt = revokedAt
    }

    public var isActive: Bool { revokedAt == nil }

    /// Freshness of the heartbeat for the Connections screen. The server's `online` flag wins
    /// when present; otherwise fall back to a staleness window.
    public func isOnline(asOf now: Date = Date(), staleAfter: TimeInterval = 90) -> Bool {
        if let online { return online }
        guard let hb = lastHeartbeat else { return false }
        return now.timeIntervalSince(hb) <= staleAfter
    }
}
