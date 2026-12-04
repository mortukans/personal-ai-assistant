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
    /// First 16 hex of SHA-256 over the device's X9.63 public key (BUILD_SPEC §14). Optional:
    /// absent on older backends and for the dev-bootstrap device (`public_key = "dev"`).
    public let publicKeyFingerprint: String?

    enum CodingKeys: String, CodingKey {
        case id, type, name
        case lastSeenAt = "last_seen_at"
        case revokedAt = "revoked_at"
        case publicKeyFingerprint = "public_key_fingerprint"
    }

    public init(id: String, type: Kind, name: String, lastSeenAt: Date?, revokedAt: Date?,
                publicKeyFingerprint: String? = nil) {
        self.id = id; self.type = type; self.name = name
        self.lastSeenAt = lastSeenAt; self.revokedAt = revokedAt
        self.publicKeyFingerprint = publicKeyFingerprint
    }

    public var isActive: Bool { revokedAt == nil }
}

// MARK: - Push token registration (BUILD_SPEC §14 PUSH-01)

public enum PushPlatform: String, Codable, Sendable, Hashable {
    case ios, watchos
}

/// Which APNs host the backend must use for this token. Debug builds run under the
/// `development` aps-environment (sandbox); TestFlight and App Store builds under `production`.
public enum PushEnvironment: String, Codable, Sendable, Hashable {
    case sandbox, production
}

/// `PUT /v1/devices/{id}/push-token` body.
public struct PushTokenRegistration: Codable, Sendable, Hashable {
    public let token: String          // hex of the APNs device token
    public let platform: PushPlatform
    public let environment: PushEnvironment

    public init(token: String, platform: PushPlatform, environment: PushEnvironment) {
        self.token = token; self.platform = platform; self.environment = environment
    }
}

/// What the app knows about its own APNs registration, shown honestly in Settings.
public enum PushRegistrationStatus: Sendable, Equatable {
    /// `registerForRemoteNotifications()` was called; no callback yet.
    case waitingForToken
    /// A token arrived but the device is not paired yet (registered right after pairing).
    case tokenHeld
    /// The backend stored the token for this environment.
    case registered(PushEnvironment)
    /// APNs refused (typically: the build has no `aps-environment` entitlement) or the backend did.
    case failed(String)

    public var summary: String {
        switch self {
        case .waitingForToken: return "Waiting for APNs"
        case .tokenHeld: return "Token held until paired"
        case .registered(let env): return "Registered (\(env.rawValue))"
        case .failed(let why): return "Not registered: \(why)"
        }
    }
}

public enum PushToken {
    /// Lower-case hex of the raw APNs token (`didRegisterForRemoteNotificationsWithDeviceToken`).
    public static func hex(_ deviceToken: Data) -> String {
        deviceToken.map { String(format: "%02x", $0) }.joined()
    }
}
