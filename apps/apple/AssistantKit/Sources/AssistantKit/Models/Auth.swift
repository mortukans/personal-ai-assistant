import Foundation

/// Access + refresh token pair. Matches openapi `TokenPair`. Also used as the body returned
/// by pairing finish and token refresh.
public struct TokenPair: Codable, Sendable, Hashable {
    public let deviceId: String
    public let accessToken: String
    public let refreshToken: String
    public let expiresIn: Int?

    enum CodingKeys: String, CodingKey {
        case deviceId = "device_id"
        case accessToken = "access_token"
        case refreshToken = "refresh_token"
        case expiresIn = "expires_in"
    }

    public init(deviceId: String, accessToken: String, refreshToken: String, expiresIn: Int?) {
        self.deviceId = deviceId; self.accessToken = accessToken
        self.refreshToken = refreshToken; self.expiresIn = expiresIn
    }
}

/// `GET /v1/me`. Matches openapi `Me`.
public struct Me: Codable, Sendable, Hashable {
    public struct User: Codable, Sendable, Hashable {
        public let id: String?
        public let createdAt: Date?
        enum CodingKeys: String, CodingKey { case id; case createdAt = "created_at" }
        public init(id: String?, createdAt: Date?) { self.id = id; self.createdAt = createdAt }
    }
    public let user: User?
    public let device: Device?
    public init(user: User?, device: Device?) { self.user = user; self.device = device }
}

// MARK: - Pairing request/response bodies

/// `POST /v1/auth/device/pair/start` response.
public struct PairStartResponse: Codable, Sendable, Hashable {
    public let pairingCode: String
    public let expiresAt: Date
    enum CodingKeys: String, CodingKey { case pairingCode = "pairing_code"; case expiresAt = "expires_at" }
    public init(pairingCode: String, expiresAt: Date) { self.pairingCode = pairingCode; self.expiresAt = expiresAt }
}

/// `POST /v1/workers/pair/start` response (owner-authenticated). The challenge is completed on the
/// PC with `python -m worker.pair <challenge>`.
public struct WorkerPairStartResponse: Codable, Sendable, Hashable {
    public let pairingChallenge: String
    public let expiresAt: Date
    enum CodingKeys: String, CodingKey { case pairingChallenge = "pairing_challenge"; case expiresAt = "expires_at" }
    public init(pairingChallenge: String, expiresAt: Date) {
        self.pairingChallenge = pairingChallenge; self.expiresAt = expiresAt
    }
}

/// Pairing codes are case-insensitive (`xxxx-xxxx-xxxx` hex, generated lowercase; BUILD_SPEC §10).
/// Both apps normalize typed input the same way before sending.
public enum PairingCode {
    public static func normalize(_ raw: String) -> String {
        raw.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    }
}

/// `POST /v1/auth/device/pair/finish` request.
public struct PairFinishRequest: Codable, Sendable, Hashable {
    public let pairingCode: String
    public let deviceType: Device.Kind
    public let publicKey: String   // base64 device public key
    public let deviceName: String

    enum CodingKeys: String, CodingKey {
        case pairingCode = "pairing_code"
        case deviceType = "device_type"
        case publicKey = "public_key"
        case deviceName = "device_name"
    }

    public init(pairingCode: String, deviceType: Device.Kind, publicKey: String, deviceName: String) {
        self.pairingCode = pairingCode; self.deviceType = deviceType
        self.publicKey = publicKey; self.deviceName = deviceName
    }
}

/// `GET /health`.
public struct HealthStatus: Codable, Sendable, Hashable {
    public let status: String
    public let version: String
    public let time: Date
    public init(status: String, version: String, time: Date) {
        self.status = status; self.version = version; self.time = time
    }
}

/// Audio transcription response (`POST /v1/audio/transcriptions`).
public struct TranscriptionResult: Codable, Sendable, Hashable {
    public let transcript: String
    public let locale: String?
    public let confidence: Double?
    public init(transcript: String, locale: String?, confidence: Double?) {
        self.transcript = transcript; self.locale = locale; self.confidence = confidence
    }
}
