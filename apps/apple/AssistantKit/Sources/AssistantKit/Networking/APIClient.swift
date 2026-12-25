import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// Async/await URLSession client for every endpoint the iOS + watchOS apps use.
///
/// Design notes:
/// - Bearer token is injected from `TokenProvider`; a 401 on an authenticated request triggers
///   exactly one refresh-and-retry (collapsed by the actor). (BUILD_SPEC §1 auth, AUTH-02.)
/// - Request building is `internal` so `@testable` tests can assert method/path/headers/body
///   without a live server.
/// - No secrets are ever embedded; the base URL is configurable via `AppConfig`.
public final class APIClient: Sendable {
    public let baseURL: URL
    private let transport: Transport
    private let tokens: TokenProvider

    public init(config: AppConfig, tokens: TokenProvider, transport: Transport = URLSessionTransport()) {
        self.baseURL = config.baseURL
        self.transport = transport
        self.tokens = tokens
    }

    // MARK: - Auth: pairing & refresh (no bearer needed)

    /// `POST /v1/auth/device/pair/start` — owner-authenticated path (needs an existing session on
    /// the phone). For a brand-new device this is triggered from an already-paired device/owner flow.
    public func startDevicePairing() async throws -> PairStartResponse {
        try await request(.POST, "/v1/auth/device/pair/start", authenticated: true, decode: PairStartResponse.self)
    }

    /// `POST /v1/auth/device/pair/finish` — exchange code + device public key for tokens.
    /// Unauthenticated (the code is the credential). On success the caller should persist the pair.
    public func finishDevicePairing(_ body: PairFinishRequest) async throws -> TokenPair {
        try await request(.POST, "/v1/auth/device/pair/finish", authenticated: false, body: body, decode: TokenPair.self)
    }

    /// Static refresh call used by the TokenProvider. Unauthenticated (refresh token is the credential).
    static func refreshTokens(baseURL: URL, transport: Transport, refreshToken: String) async throws -> TokenPair {
        struct Body: Encodable { let refresh_token: String }
        var req = URLRequest(url: baseURL.appendingPathComponent("v1/auth/token/refresh"))
        req.httpMethod = HTTPMethod.POST.rawValue
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        req.httpBody = try Wire.encoder.encode(Body(refresh_token: refreshToken))
        let (data, http) = try await transport.send(req)
        if http.statusCode == 401 { throw APIError.unauthorized }
        guard (200..<300).contains(http.statusCode) else {
            throw APIError.server(status: http.statusCode, body: try? Wire.decoder.decode(APIErrorBody.self, from: data))
        }
        return try Wire.decoder.decode(TokenPair.self, from: data)
    }

    // MARK: - Health (unauthenticated)

    public func health() async throws -> HealthStatus {
        try await request(.GET, "/health", authenticated: false, decode: HealthStatus.self)
    }

    // MARK: - Me / devices / workers

    public func me() async throws -> Me {
        try await request(.GET, "/v1/me", decode: Me.self)
    }
    public func devices() async throws -> [Device] {
        try await request(.GET, "/v1/devices", decode: [Device].self)
    }
    public func revokeDevice(_ id: String) async throws {
        try await requestVoid(.DELETE, "/v1/devices/\(id)")
    }

    /// `PUT /v1/devices/{id}/push-token` — store this device's APNs token (own device only;
    /// BUILD_SPEC §14 PUSH-01). 200/204; the body says which APNs environment the token belongs to.
    public func registerPushToken(deviceId: String, token: String,
                                  platform: PushPlatform, environment: PushEnvironment) async throws {
        let body = PushTokenRegistration(token: token, platform: platform, environment: environment)
        try await requestVoid(.PUT, "/v1/devices/\(deviceId)/push-token", body: body)
    }

    /// `DELETE /v1/devices/{id}/push-token` — clear the stored token (sign-out).
    public func unregisterPushToken(deviceId: String) async throws {
        try await requestVoid(.DELETE, "/v1/devices/\(deviceId)/push-token")
    }

    public func workers() async throws -> [Worker] {
        try await request(.GET, "/v1/workers", decode: [Worker].self)
    }
    /// `POST /v1/workers/{id}/pause` — server kill switch: the worker keeps heartbeating but
    /// `next-task` returns nothing until resumed (BUILD_SPEC §14). 204.
    public func pauseWorker(_ id: String) async throws {
        try await requestVoid(.POST, "/v1/workers/\(id)/pause")
    }
    /// `POST /v1/workers/{id}/resume` — clears the pause. 204.
    public func resumeWorker(_ id: String) async throws {
        try await requestVoid(.POST, "/v1/workers/\(id)/resume")
    }
    /// `DELETE /v1/workers/{id}` — revokes the worker token for good; in-flight tasks return to
    /// `queued` via stale-lease recovery. 204; unknown or foreign → 404.
    public func removeWorker(_ id: String) async throws {
        try await requestVoid(.DELETE, "/v1/workers/\(id)")
    }
    /// `POST /v1/workers/pair/start` — owner-authenticated. Returns the challenge the PC completes
    /// with `python -m worker.pair <challenge>`.
    public func startWorkerPairing() async throws -> WorkerPairStartResponse {
        try await request(.POST, "/v1/workers/pair/start", decode: WorkerPairStartResponse.self)
    }

    // MARK: - Projects

    public func projects() async throws -> [Project] {
        try await request(.GET, "/v1/projects", decode: [Project].self)
    }
    public func createProject(_ body: ProjectCreate) async throws -> Project {
        try await request(.POST, "/v1/projects", body: body, decode: Project.self)
    }

    // MARK: - Tasks

    public func tasks(status: TaskState? = nil) async throws -> [AssistantTask] {
        var items: [URLQueryItem] = []
        if let status { items.append(URLQueryItem(name: "status", value: status.rawValue)) }
        return try await request(.GET, "/v1/tasks", query: items, decode: [AssistantTask].self)
    }

    /// `POST /v1/tasks`. Idempotent via `client_request_id`; the server returns the SAME task on a
    /// replay (200) vs a fresh create (201) — we decode the body the same way either way.
    public func createTask(_ body: TaskCreate) async throws -> AssistantTask {
        try await request(.POST, "/v1/tasks", body: body, decode: AssistantTask.self)
    }

    public func taskDetail(_ id: String) async throws -> TaskDetail {
        try await request(.GET, "/v1/tasks/\(id)", decode: TaskDetail.self)
    }

    /// Poll events after a cursor. For the SSE path see `SSEClient`; polling is the reliable
    /// fallback and the only mode used on watchOS (background-first, no long-lived streams).
    public func events(taskId: String, after sequence: Int = 0) async throws -> [Event] {
        let q = [URLQueryItem(name: "after", value: String(sequence))]
        return try await request(.GET, "/v1/tasks/\(taskId)/events", query: q, decode: [Event].self)
    }

    public func cancelTask(_ id: String) async throws {
        try await requestVoid(.POST, "/v1/tasks/\(id)/cancel")
    }

    // MARK: - Artifacts (the diff and command logs the worker uploaded; BUILD_SPEC §11)

    /// `GET /v1/tasks/{id}/artifacts` — owner-scoped metadata list.
    public func artifacts(taskId: String) async throws -> [ArtifactMeta] {
        try await request(.GET, "/v1/tasks/\(taskId)/artifacts", decode: [ArtifactMeta].self)
    }

    /// `GET /v1/tasks/{id}/artifacts/{artifact_id}` — the raw bytes, decoded as UTF-8 text.
    /// Invalid byte sequences become U+FFFD replacement characters rather than failing, so a
    /// patch with a stray binary hunk still renders.
    public func artifactText(taskId: String, artifactId: String) async throws -> String {
        let data = try await perform(.GET, "/v1/tasks/\(taskId)/artifacts/\(artifactId)",
                                     authenticated: true, rawBody: nil, contentType: nil,
                                     accept: "text/plain, text/x-diff, */*")
        return String(decoding: data, as: UTF8.self)
    }

    // MARK: - Approvals

    /// `GET /v1/approvals?status=pending` — this user's pending, unexpired approvals across tasks.
    /// Lets Home/watch show approvals without opening every task (BUILD_SPEC §10 live updates).
    public func pendingApprovals() async throws -> [Approval] {
        let q = [URLQueryItem(name: "status", value: "pending")]
        return try await request(.GET, "/v1/approvals", query: q, decode: [Approval].self)
    }

    /// `POST /v1/approvals/{id}/decision`. A 409 means the approval was stale/expired/replayed
    /// (APR-01/APR-02) and is surfaced as `.conflict` — the UI must re-fetch, never assume success.
    public func decideApproval(_ id: String, decision: ApprovalDecision, nonce: String) async throws -> Approval {
        let body = ApprovalDecisionRequest(decision: decision, nonce: nonce)
        return try await request(.POST, "/v1/approvals/\(id)/decision", body: body, decode: Approval.self)
    }

    // MARK: - Assistant turns (the intent step, BUILD_SPEC §13)

    /// `POST /v1/assistant/turns` — the server answers or proposes a task; it never enqueues one.
    /// Idempotent on `client_request_id` (a replay returns the stored turn).
    public func assistantTurn(_ body: AssistantTurnRequest) async throws -> AssistantTurn {
        try await request(.POST, "/v1/assistant/turns", body: body, decode: AssistantTurn.self)
    }

    // MARK: - Conversations / messages

    /// `GET /v1/conversations` — the owner's conversations, newest first.
    public func conversations() async throws -> [ConversationSummary] {
        try await request(.GET, "/v1/conversations", decode: [ConversationSummary].self)
    }

    public func createConversation() async throws -> Conversation {
        try await request(.POST, "/v1/conversations", decode: Conversation.self)
    }
    public func messages(conversationId: String) async throws -> [Message] {
        try await request(.GET, "/v1/conversations/\(conversationId)/messages", decode: [Message].self)
    }
    public func postMessage(conversationId: String, content: String) async throws -> Message {
        try await request(.POST, "/v1/conversations/\(conversationId)/messages",
                          body: MessageCreate(content: content), decode: Message.self)
    }

    // MARK: - My data (BUILD_SPEC §14 export / delete-me)

    /// `GET /v1/me/export` — the owner's data as one JSON document (never tokens, hashes or
    /// provider keys). Returned as raw bytes so the app can write and share the file verbatim.
    public func exportMyData() async throws -> Data {
        try await perform(.GET, "/v1/me/export", authenticated: true,
                          rawBody: nil, contentType: nil, accept: "application/json")
    }

    /// `DELETE /v1/me` — revokes every session and token and deletes the owner's rows and blobs.
    /// 204. The caller must sign out locally afterwards (the tokens are dead server-side).
    public func deleteMe() async throws {
        try await requestVoid(.DELETE, "/v1/me")
    }

    // MARK: - Audio

    /// Upload an audio clip for transcription (multipart). Returns text + locale + confidence.
    public func transcribe(audioFileURL: URL, locale: String? = nil,
                           contentType: String = "audio/m4a") async throws -> TranscriptionResult {
        let fileData = try Data(contentsOf: audioFileURL)
        return try await transcribe(audioData: fileData, filename: audioFileURL.lastPathComponent,
                                    locale: locale, contentType: contentType)
    }

    public func transcribe(audioData: Data, filename: String, locale: String? = nil,
                           contentType: String = "audio/m4a") async throws -> TranscriptionResult {
        let boundary = "Boundary-\(UUID().uuidString)"
        var body = Data()
        func append(_ s: String) { body.append(s.data(using: .utf8)!) }
        append("--\(boundary)\r\n")
        append("Content-Disposition: form-data; name=\"audio\"; filename=\"\(filename)\"\r\n")
        append("Content-Type: \(contentType)\r\n\r\n")
        body.append(audioData)
        append("\r\n")
        if let locale {
            append("--\(boundary)\r\n")
            append("Content-Disposition: form-data; name=\"locale\"\r\n\r\n")
            append("\(locale)\r\n")
        }
        append("--\(boundary)--\r\n")
        return try await request(.POST, "/v1/audio/transcriptions",
                                 rawBody: body,
                                 contentType: "multipart/form-data; boundary=\(boundary)",
                                 decode: TranscriptionResult.self)
    }

    /// Synthesize speech; returns raw audio bytes (audio/mpeg by contract).
    public func speech(text: String, voice: String? = nil) async throws -> Data {
        struct Body: Encodable { let text: String; let voice: String? }
        return try await requestData(.POST, "/v1/audio/speech",
                                     body: Body(text: text, voice: voice), accept: "audio/mpeg")
    }

    // MARK: - Core request machinery

    func request<Response: Decodable, Body: Encodable>(
        _ method: HTTPMethod, _ path: String, query: [URLQueryItem] = [],
        authenticated: Bool = true, body: Body, decode: Response.Type
    ) async throws -> Response {
        let data = try await perform(method, path, query: query, authenticated: authenticated,
                                     rawBody: try Wire.encoder.encode(body),
                                     contentType: "application/json", accept: "application/json")
        return try decodeResponse(Response.self, from: data)
    }

    func request<Response: Decodable>(
        _ method: HTTPMethod, _ path: String, query: [URLQueryItem] = [],
        authenticated: Bool = true, decode: Response.Type
    ) async throws -> Response {
        let data = try await perform(method, path, query: query, authenticated: authenticated,
                                     rawBody: nil, contentType: nil, accept: "application/json")
        return try decodeResponse(Response.self, from: data)
    }

    func request<Response: Decodable>(
        _ method: HTTPMethod, _ path: String, query: [URLQueryItem] = [],
        authenticated: Bool = true, rawBody: Data, contentType: String, decode: Response.Type
    ) async throws -> Response {
        let data = try await perform(method, path, query: query, authenticated: authenticated,
                                     rawBody: rawBody, contentType: contentType, accept: "application/json")
        return try decodeResponse(Response.self, from: data)
    }

    func requestData<Body: Encodable>(
        _ method: HTTPMethod, _ path: String, authenticated: Bool = true, body: Body, accept: String
    ) async throws -> Data {
        try await perform(method, path, authenticated: authenticated,
                          rawBody: try Wire.encoder.encode(body), contentType: "application/json", accept: accept)
    }

    func requestVoid(_ method: HTTPMethod, _ path: String, authenticated: Bool = true) async throws {
        _ = try await perform(method, path, authenticated: authenticated,
                              rawBody: nil, contentType: nil, accept: "application/json")
    }

    /// JSON body, no decoded response (204 / empty 200).
    func requestVoid<Body: Encodable>(_ method: HTTPMethod, _ path: String,
                                      authenticated: Bool = true, body: Body) async throws {
        _ = try await perform(method, path, authenticated: authenticated,
                              rawBody: try Wire.encoder.encode(body),
                              contentType: "application/json", accept: "application/json")
    }

    private func decodeResponse<Response: Decodable>(_ type: Response.Type, from data: Data) throws -> Response {
        if data.isEmpty, let empty = EmptyResponse() as? Response { return empty }
        do { return try Wire.decoder.decode(Response.self, from: data) }
        catch { throw APIError.decoding(String(describing: error)) }
    }

    /// Builds the request, sends it, and on a 401 for an authenticated call refreshes once and retries.
    private func perform(_ method: HTTPMethod, _ path: String, query: [URLQueryItem] = [],
                         authenticated: Bool, rawBody: Data?, contentType: String?, accept: String) async throws -> Data {
        var req = try makeRequest(method, path, query: query, rawBody: rawBody, contentType: contentType, accept: accept)
        var sentToken = ""
        if authenticated {
            let token = try await tokens.accessToken()
            sentToken = token
            req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        }

        var (data, http) = try await transport.send(req)

        if http.statusCode == 401 && authenticated {
            // AUTH-02: single refresh-and-retry.
            let fresh = try await tokens.accessToken(replacing: sentToken)
            var retry = try makeRequest(method, path, query: query, rawBody: rawBody, contentType: contentType, accept: accept)
            retry.setValue("Bearer \(fresh)", forHTTPHeaderField: "Authorization")
            (data, http) = try await transport.send(retry)
        }

        try Self.mapError(status: http.statusCode, data: data)
        return data
    }

    /// Pure request builder — asserted directly by APIClientTests.
    func makeRequest(_ method: HTTPMethod, _ path: String, query: [URLQueryItem] = [],
                     rawBody: Data?, contentType: String?, accept: String) throws -> URLRequest {
        let relative = String(path.drop(while: { $0 == "/" }))
        guard var components = URLComponents(url: baseURL.appendingPathComponent(relative),
                                             resolvingAgainstBaseURL: false) else {
            throw APIError.notConfigured
        }
        if !query.isEmpty { components.queryItems = query }
        guard let url = components.url else { throw APIError.notConfigured }
        var req = URLRequest(url: url)
        req.httpMethod = method.rawValue
        req.setValue(accept, forHTTPHeaderField: "Accept")
        if let contentType { req.setValue(contentType, forHTTPHeaderField: "Content-Type") }
        if let rawBody { req.httpBody = rawBody }
        return req
    }

    static func mapError(status: Int, data: Data) throws {
        guard !(200..<300).contains(status) else { return }
        let body = try? Wire.decoder.decode(APIErrorBody.self, from: data)
        switch status {
        case 401: throw APIError.unauthorized
        case 403: throw APIError.forbidden
        case 404: throw APIError.notFound
        case 409: throw APIError.conflict(body)
        case 422: throw APIError.validation(body)
        case 429: throw APIError.rateLimited
        default: throw APIError.server(status: status, body: body)
        }
    }
}

/// Decodes from an empty 204 body for void-ish typed calls.
public struct EmptyResponse: Decodable, Sendable { public init() {} }
