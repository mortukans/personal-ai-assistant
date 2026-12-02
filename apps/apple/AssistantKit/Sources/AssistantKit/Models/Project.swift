import Foundation

/// A project. The `pathKey` is a LOGICAL key the worker maps to a local absolute path.
/// The mobile client never supplies or knows the filesystem path (BUILD_SPEC §7).
/// Matches openapi `Project`.
public struct Project: Codable, Sendable, Identifiable, Hashable {
    public let id: String
    public let displayName: String
    public let workerId: String
    public let pathKey: String

    enum CodingKeys: String, CodingKey {
        case id
        case displayName = "display_name"
        case workerId = "worker_id"
        case pathKey = "path_key"
    }

    public init(id: String, displayName: String, workerId: String, pathKey: String) {
        self.id = id; self.displayName = displayName; self.workerId = workerId; self.pathKey = pathKey
    }
}

/// Request body for `POST /v1/projects`.
public struct ProjectCreate: Codable, Sendable, Hashable {
    public let displayName: String
    public let workerId: String
    public let pathKey: String

    enum CodingKeys: String, CodingKey {
        case displayName = "display_name"
        case workerId = "worker_id"
        case pathKey = "path_key"
    }

    public init(displayName: String, workerId: String, pathKey: String) {
        self.displayName = displayName; self.workerId = workerId; self.pathKey = pathKey
    }
}
