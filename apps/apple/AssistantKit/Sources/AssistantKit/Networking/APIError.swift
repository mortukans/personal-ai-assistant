import Foundation

/// RFC-7807-ish error body from the backend (BUILD_SPEC §1).
public struct APIErrorBody: Codable, Sendable, Hashable {
    public struct Inner: Codable, Sendable, Hashable {
        public let code: String
        public let message: String
        public let requestId: String?
        enum CodingKeys: String, CodingKey { case code, message; case requestId = "request_id" }
    }
    public let error: Inner
}

/// Typed client errors.
public enum APIError: Error, Sendable, Equatable {
    case notConfigured
    case offline                      // no network path — used by WATCH-02 no-false-submission logic
    case unauthorized                 // 401; triggers the refresh flow
    case forbidden                    // 403
    case notFound                     // 404
    case conflict(APIErrorBody?)      // 409 (idempotency / stale-or-expired approval)
    case validation(APIErrorBody?)    // 422
    case rateLimited                  // 429
    case server(status: Int, body: APIErrorBody?)
    case decoding(String)
    case transport(String)
    case cancelled

    public var isAuthExpired: Bool { self == .unauthorized }

    /// Human-facing copy. Honest about what did NOT happen (no false success).
    public var userMessage: String {
        switch self {
        case .notConfigured: return "No backend is configured. Set the server URL in Settings."
        case .offline: return "You're offline. Nothing was submitted — try again when you have a connection."
        case .unauthorized: return "Your session expired. Sign in again."
        case .forbidden: return "You don't have access to that."
        case .notFound: return "That item no longer exists."
        case .conflict(let b): return b?.error.message ?? "That action is stale or already decided."
        case .validation(let b): return b?.error.message ?? "The request was rejected as invalid."
        case .rateLimited: return "Too many requests. Give it a moment."
        case .server(let status, let b): return b?.error.message ?? "Server error (\(status))."
        case .decoding(let d): return "Couldn't read the server response. \(d)"
        case .transport(let t): return "Network error. \(t)"
        case .cancelled: return "Canceled."
        }
    }
}
