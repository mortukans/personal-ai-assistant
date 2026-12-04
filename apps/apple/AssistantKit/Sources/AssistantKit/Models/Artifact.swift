import Foundation

/// Metadata for a task artifact the worker uploaded (the real `git diff`, command logs).
/// Matches openapi `ArtifactMeta` (BUILD_SPEC §11). The bytes are fetched separately via
/// `APIClient.artifactText(taskId:artifactId:)`; the client identifies the diff by `kind`, never
/// by a name prefix (the old `diff-ref:` placeholder is gone).
public struct ArtifactMeta: Codable, Sendable, Identifiable, Hashable {
    /// Artifact kinds. String-backed with an `unknown` escape hatch so a new server kind never
    /// fails decoding on an older client (same pattern as `EventType`).
    public enum Kind: RawRepresentable, Codable, Sendable, Hashable {
        case diff, log, result
        case unknown(String)

        public init(rawValue: String) {
            switch rawValue {
            case "diff": self = .diff
            case "log": self = .log
            case "result": self = .result
            default: self = .unknown(rawValue)
            }
        }

        public var rawValue: String {
            switch self {
            case .diff: return "diff"
            case .log: return "log"
            case .result: return "result"
            case .unknown(let s): return s
            }
        }

        public init(from decoder: Decoder) throws {
            let c = try decoder.singleValueContainer()
            self = Kind(rawValue: try c.decode(String.self))
        }

        public func encode(to encoder: Encoder) throws {
            var c = encoder.singleValueContainer()
            try c.encode(rawValue)
        }
    }

    public let id: String
    public let taskId: String
    public let kind: Kind
    public let name: String
    /// Size in bytes.
    public let size: Int
    /// sha256 hex of the content (content-addressed store); optional on the wire.
    public let contentHash: String?
    public let createdAt: Date

    enum CodingKeys: String, CodingKey {
        case id
        case taskId = "task_id"
        case kind, name, size
        case contentHash = "content_hash"
        case createdAt = "created_at"
    }

    public init(id: String, taskId: String, kind: Kind, name: String, size: Int,
                contentHash: String? = nil, createdAt: Date) {
        self.id = id; self.taskId = taskId; self.kind = kind; self.name = name
        self.size = size; self.contentHash = contentHash; self.createdAt = createdAt
    }
}
