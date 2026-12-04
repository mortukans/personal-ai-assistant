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
    /// Server kill switch (BUILD_SPEC §14): a paused worker heartbeats but never claims a task.
    /// Defaults to `false` when an older backend omits the field.
    public let paused: Bool

    enum CodingKeys: String, CodingKey {
        case id, name, platform, capabilities, online, paused
        case lastHeartbeat = "last_heartbeat"
        case revokedAt = "revoked_at"
    }

    public init(id: String, name: String, platform: String, capabilities: [String],
                lastHeartbeat: Date?, online: Bool?, revokedAt: Date?, paused: Bool = false) {
        self.id = id; self.name = name; self.platform = platform; self.capabilities = capabilities
        self.lastHeartbeat = lastHeartbeat; self.online = online; self.revokedAt = revokedAt
        self.paused = paused
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.id = try c.decode(String.self, forKey: .id)
        self.name = try c.decode(String.self, forKey: .name)
        self.platform = try c.decode(String.self, forKey: .platform)
        self.capabilities = try c.decodeIfPresent([String].self, forKey: .capabilities) ?? []
        self.lastHeartbeat = try c.decodeIfPresent(Date.self, forKey: .lastHeartbeat)
        self.online = try c.decodeIfPresent(Bool.self, forKey: .online)
        self.revokedAt = try c.decodeIfPresent(Date.self, forKey: .revokedAt)
        self.paused = try c.decodeIfPresent(Bool.self, forKey: .paused) ?? false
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
