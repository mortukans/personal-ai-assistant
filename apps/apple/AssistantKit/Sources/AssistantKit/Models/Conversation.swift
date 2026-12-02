import Foundation

/// A conversation. Matches openapi `Conversation`.
public struct Conversation: Codable, Sendable, Identifiable, Hashable {
    public let id: String
    public let createdAt: Date?

    enum CodingKeys: String, CodingKey {
        case id
        case createdAt = "created_at"
    }

    public init(id: String, createdAt: Date?) {
        self.id = id; self.createdAt = createdAt
    }
}

/// A chat message. Matches openapi `Message`.
public struct Message: Codable, Sendable, Identifiable, Hashable {
    public enum Role: String, Codable, Sendable, Hashable {
        case user, assistant, system
    }

    public let id: String
    public let conversationId: String?
    public let role: Role
    public let content: String
    public let createdAt: Date?
    public let provider: String?

    enum CodingKeys: String, CodingKey {
        case id
        case conversationId = "conversation_id"
        case role, content, provider
        case createdAt = "created_at"
    }

    public init(id: String, conversationId: String?, role: Role, content: String,
                createdAt: Date?, provider: String?) {
        self.id = id; self.conversationId = conversationId; self.role = role
        self.content = content; self.createdAt = createdAt; self.provider = provider
    }
}

/// Request body for `POST /v1/conversations/{id}/messages`.
public struct MessageCreate: Codable, Sendable, Hashable {
    public let content: String
    public init(content: String) { self.content = content }
}
