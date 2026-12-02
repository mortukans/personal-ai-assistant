import Foundation

/// Bundles the configured client, token provider and SSE client for an app. Create one per app
/// launch. Both the iOS and watchOS apps build their own session (the watch is independent and
/// authenticates on-device).
public final class AssistantSession: Sendable {
    public let config: AppConfig
    public let tokens: TokenProvider
    public let api: APIClient
    public let sse: SSEClient

    public init(config: AppConfig = .resolve(), tokenStore: TokenStore,
                transport: Transport = URLSessionTransport()) {
        self.config = config
        let provider = TokenProvider(store: tokenStore, baseURL: config.baseURL, transport: transport)
        self.tokens = provider
        self.api = APIClient(config: config, tokens: provider, transport: transport)
        self.sse = SSEClient(config: config, tokens: provider)
    }

    public func isPaired() async -> Bool { await tokens.isPaired }

    /// Finish pairing and persist the resulting tokens so subsequent calls are authenticated.
    @discardableResult
    public func completePairing(_ request: PairFinishRequest) async throws -> TokenPair {
        let pair = try await api.finishDevicePairing(request)
        try await tokens.store(pair)
        return pair
    }

    public func signOut() async throws { try await tokens.signOut() }
}
