import Foundation

/// Serializes token reads and refreshes so that a burst of 401s triggers exactly ONE refresh.
/// An `actor` gives us that mutual exclusion for free under Swift 6 concurrency.
///
/// The provider performs its own refresh using the injected `baseURL` + `transport`. This avoids a
/// retain cycle with `APIClient` and removes any ordering race around wiring a handler.
public actor TokenProvider {
    private let backingStore: TokenStore
    private let baseURL: URL
    private let transport: Transport
    private var cached: TokenPair?
    private var inFlight: Task<TokenPair, Error>?
    private var onSessionEnded: (@Sendable () -> Void)?

    public init(store: TokenStore, baseURL: URL, transport: Transport = URLSessionTransport()) {
        self.backingStore = store
        self.baseURL = baseURL
        self.transport = transport
        self.cached = store.load()
    }

    public var isPaired: Bool { cached != nil }
    public func currentAccessToken() -> String? { cached?.accessToken }
    public func deviceId() -> String? { cached?.deviceId }

    public func store(_ pair: TokenPair) throws {
        try backingStore.save(pair)
        cached = pair
    }

    /// Called when the backend rejected the refresh token (revoked, expired) and the tokens were
    /// cleared, so the app can leave its paired screens. Not called for a user's own `signOut()`.
    public func setSessionEndedHandler(_ handler: @escaping @Sendable () -> Void) {
        onSessionEnded = handler
    }

    public func signOut() throws {
        try backingStore.clear()
        cached = nil
        inFlight?.cancel()
        inFlight = nil
    }

    /// The token to retry with after `rejected` got a 401. When another call already refreshed in
    /// the meantime, its token is returned: refreshing again would rotate the session once more and
    /// kill the token the other calls are using right now.
    public func accessToken(replacing rejected: String) async throws -> String {
        if inFlight == nil, let current = cached?.accessToken, current != rejected { return current }
        return try await accessToken(forceRefresh: true)
    }

    /// Returns a valid access token, refreshing if `forceRefresh` or none cached.
    /// Collapses concurrent callers onto one in-flight refresh.
    public func accessToken(forceRefresh: Bool = false) async throws -> String {
        if !forceRefresh, let token = cached?.accessToken { return token }

        if let inFlight {
            return try await inFlight.value.accessToken
        }

        guard let refreshToken = cached?.refreshToken else { throw APIError.unauthorized }

        let base = baseURL
        let t = transport
        let task = Task { () throws -> TokenPair in
            try await APIClient.refreshTokens(baseURL: base, transport: t, refreshToken: refreshToken)
        }
        inFlight = task
        defer { inFlight = nil }

        do {
            let fresh = try await task.value
            // Signed out (or paired anew) while the refresh was running: never bring the old session back.
            guard cached?.refreshToken == refreshToken else { throw APIError.cancelled }
            try store(fresh)
            return fresh.accessToken
        } catch {
            // A failed refresh (401) means the session is dead; clear so the UI routes to onboarding.
            if case APIError.unauthorized = error, cached?.refreshToken == refreshToken {
                try? signOut()
                onSessionEnded?()
            }
            throw error
        }
    }
}
