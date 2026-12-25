import XCTest
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif
@testable import AssistantKit

/// Serves scripted SSE bytes and then keeps the connection OPEN, like the backend does while a
/// task is still running. Goes through the real `URLSession.bytes(for:).lines` path.
final class OpenSSEProtocol: URLProtocol {
    nonisolated(unsafe) static var body = Data()
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        let http = HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: "HTTP/1.1",
                                   headerFields: ["Content-Type": "text/event-stream"])!
        client?.urlProtocol(self, didReceive: http, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Self.body)
        // Deliberately no urlProtocolDidFinishLoading: the task is not terminal yet.
    }
    override func stopLoading() {}

    static func session() -> URLSession {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [OpenSSEProtocol.self]
        return URLSession(configuration: config)
    }

    /// Same framing as the backend's `sse_frame`.
    static func frame(_ sequence: Int, _ type: String) -> String {
        "id: \(sequence)\nevent: \(type)\ndata: {\"event_id\":\"e\(sequence)\",\"task_id\":\"t-1\",\"sequence\":\(sequence),"
            + "\"type\":\"\(type)\",\"occurred_at\":\"2026-12-02T12:00:00.123Z\",\"payload\":{},\"visibility\":\"owner\"}\n\n"
    }
}

private actor Collected {
    private(set) var sequences: [Int] = []
    func add(_ s: Int) { sequences.append(s) }
}

/// A 401 for the OLD token on `/v1/devices` arrives only after another call already refreshed.
private actor LateUnauthorizedTransport: Transport {
    private(set) var refreshCount = 0
    private var valid = "OLD-EXPIRED"
    func send(_ request: URLRequest) async throws -> (Data, HTTPURLResponse) {
        func reply(_ status: Int, _ json: String) -> (Data, HTTPURLResponse) {
            (Data(json.utf8), HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: "HTTP/1.1", headerFields: nil)!)
        }
        if request.url?.path == "/v1/auth/token/refresh" {
            refreshCount += 1
            valid = "NEW\(refreshCount)"   // rotation kills the previous access token, like the backend
            return reply(200, "{\"device_id\":\"d1\",\"access_token\":\"\(valid)\",\"refresh_token\":\"R\(refreshCount)\",\"expires_in\":3600}")
        }
        let presented = request.value(forHTTPHeaderField: "Authorization")
        if request.url?.path == "/v1/devices", presented == "Bearer OLD" {
            while refreshCount == 0 { try await Task.sleep(for: .milliseconds(5)) }
            try await Task.sleep(for: .milliseconds(50))
        }
        guard presented == "Bearer \(valid)" else {
            return reply(401, #"{"error":{"code":"unauthorized","message":"expired"}}"#)
        }
        return reply(200, request.url?.path == "/v1/devices" ? "[]" : #"{"user":{"id":"u1","created_at":"2026-12-02T12:00:00Z"}}"#)
    }
}

private struct CancelledTransport: Transport {
    func send(_ request: URLRequest) async throws -> (Data, HTTPURLResponse) { throw APIError.cancelled }
}

final class LiveStreamAndRefreshTests: XCTestCase {
    private let config = AppConfig(baseURL: URL(string: "http://localhost:8077")!)
    private func tokens(_ transport: Transport, access: String = "AT") -> TokenProvider {
        TokenProvider(store: InMemoryTokenStore(TokenPair(deviceId: "d1", accessToken: access, refreshToken: "RT", expiresIn: 3600)),
                      baseURL: config.baseURL, transport: transport)
    }

    func testEventsArriveWhileTheStreamIsStillOpen() async throws {
        OpenSSEProtocol.body = Data((OpenSSEProtocol.frame(1, "task.created") + ": keepalive\n\n"
                                     + OpenSSEProtocol.frame(2, "task.started")).utf8)
        let sse = SSEClient(config: config, tokens: tokens(StubTransport()), session: OpenSSEProtocol.session())
        let collected = Collected()
        let reader = Task {
            for try await event in sse.stream(taskId: "t-1", after: 0) { await collected.add(event.sequence) }
        }
        for _ in 0..<100 {
            if await collected.sequences.count == 2 { break }
            try await Task.sleep(for: .milliseconds(20))
        }
        reader.cancel()
        let got = await collected.sequences
        XCTAssertEqual(got, [1, 2], "events must be delivered before the server closes the stream")
    }

    @MainActor
    func testStateChangeOnTheStreamRefreshesTheDetail() async throws {
        OpenSSEProtocol.body = Data(OpenSSEProtocol.frame(1, "task.awaiting_approval").utf8)
        let stub = StubTransport()
        stub.handler = { req in
            let path = req.url?.path ?? ""
            let json = path.hasSuffix("/events") ? "[]" : #"{"id":"t-1","task_type":"coding.request","state":"awaiting_approval","project_id":null,"worker_id":null,"instruction":"fix","requested_capabilities":["read_repo"],"created_at":"2026-12-02T12:00:00Z","updated_at":"2026-12-02T12:00:00Z"}"#
            return StubTransport.Response(status: 200, body: Data(json.utf8))
        }
        let provider = tokens(stub)
        let store = TaskStore(client: APIClient(config: config, tokens: provider, transport: stub))
        store.startStreaming("t-1", sse: SSEClient(config: config, tokens: provider, session: OpenSSEProtocol.session()))
        for _ in 0..<100 {
            if store.detailByID["t-1"] != nil { break }
            try await Task.sleep(for: .milliseconds(20))
        }
        store.stopStreaming("t-1")
        XCTAssertEqual(store.detailByID["t-1"]?.task.state, .awaitingApproval,
                       "the approval card needs the fresh detail while the stream is still open")
    }

    func testLate401ReusesTheAlreadyRefreshedToken() async throws {
        let transport = LateUnauthorizedTransport()
        let client = APIClient(config: config, tokens: tokens(transport, access: "OLD"), transport: transport)
        async let devices = client.devices()
        async let me = client.me()
        _ = try await (devices, me)
        let count = await transport.refreshCount
        XCTAssertEqual(count, 1, "one expiry must cause one refresh, however late the other 401s arrive")
    }

    @MainActor
    func testCancelledRequestIsNotReportedAsAnError() async {
        let transport = CancelledTransport()
        let store = TaskStore(client: APIClient(config: config, tokens: tokens(transport), transport: transport))
        await store.refreshTasks()
        XCTAssertNil(store.lastError, "leaving a screen cancels its request; that is not a failure")
        await store.loadDetail("t-1")
        XCTAssertNil(store.lastError)
    }

    func testDeadSessionNotifiesTheAppOnce() async throws {
        let stub = StubTransport()
        stub.handler = { _ in StubTransport.Response(status: 401, body: Data()) }
        let provider = tokens(stub)
        let client = APIClient(config: config, tokens: provider, transport: stub)
        let ended = expectation(description: "session ended")   // over-fulfilment fails the test
        await provider.setSessionEndedHandler { ended.fulfill() }
        _ = try? await client.me()
        _ = try? await client.me()
        await fulfillment(of: [ended], timeout: 2)
        let paired = await provider.isPaired
        XCTAssertFalse(paired)
    }

    func testOwnSignOutDoesNotReportADeadSession() async throws {
        let provider = tokens(StubTransport())
        let ended = expectation(description: "session ended")
        ended.isInverted = true
        await provider.setSessionEndedHandler { ended.fulfill() }
        try await provider.signOut()
        await fulfillment(of: [ended], timeout: 0.2)
    }

    func testSecondAttemptKeepsTheIdempotencyKeyOnlyWhenUnchanged() {
        func body(_ text: String) -> TaskCreate {
            TaskCreate(projectId: "p1", workerId: "w1", taskType: .codingRequest, instruction: text)
        }
        let first = body("fix")
        XCTAssertEqual(body("fix").retrying(first).clientRequestId, first.clientRequestId)
        XCTAssertNotEqual(body("fix it").retrying(first).clientRequestId, first.clientRequestId)
        XCTAssertNotEqual(body("fix").retrying(nil).clientRequestId, first.clientRequestId)
    }
}
