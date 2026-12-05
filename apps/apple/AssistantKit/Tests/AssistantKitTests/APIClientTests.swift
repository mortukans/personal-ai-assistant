import XCTest
@testable import AssistantKit

/// APIClient request building + 401 refresh flow (AUTH-02) using a scripted transport. No live server.
final class APIClientTests: XCTestCase {

    private func makeClient(store: TokenStore, transport: Transport) -> (APIClient, TokenProvider) {
        let config = AppConfig(baseURL: URL(string: "http://localhost:8077")!)
        let provider = TokenProvider(store: store, baseURL: config.baseURL, transport: transport)
        let client = APIClient(config: config, tokens: provider, transport: transport)
        return (client, provider)
    }

    func testRequestBuildingPathMethodHeadersBody() async throws {
        let store = InMemoryTokenStore(TokenPair(deviceId: "d1", accessToken: "AT", refreshToken: "RT", expiresIn: 3600))
        let stub = StubTransport()
        let (client, _) = makeClient(store: store, transport: stub)
        stub.enqueue(status: 201, json: #"{"id":"t-1","task_type":"coding.request","state":"created","project_id":null,"worker_id":null,"instruction":"fix","requested_capabilities":["read_repo"],"created_at":"2026-12-02T12:00:00Z","updated_at":"2026-12-02T12:00:00Z"}"#)

        let create = TaskCreate(clientRequestId: "req-1", taskType: .codingRequest, instruction: "fix",
                                requestedCapabilities: [.readRepo])
        let task = try await client.createTask(create)
        XCTAssertEqual(task.id, "t-1")

        let req = try XCTUnwrap(stub.lastRequest)
        XCTAssertEqual(req.httpMethod, "POST")
        XCTAssertEqual(req.url?.path, "/v1/tasks")
        XCTAssertEqual(req.value(forHTTPHeaderField: "Authorization"), "Bearer AT")
        XCTAssertEqual(req.value(forHTTPHeaderField: "Content-Type"), "application/json")
        // Body preserves the idempotency key and snake_case field names.
        let body = try XCTUnwrap(req.httpBody)
        let json = try JSONSerialization.jsonObject(with: body) as? [String: Any]
        XCTAssertEqual(json?["client_request_id"] as? String, "req-1")
        XCTAssertEqual(json?["task_type"] as? String, "coding.request")
        XCTAssertEqual(json?["requested_capabilities"] as? [String], ["read_repo"])
    }

    func testQueryParameterEncoding() async throws {
        let store = InMemoryTokenStore(TokenPair(deviceId: "d1", accessToken: "AT", refreshToken: "RT", expiresIn: 3600))
        let stub = StubTransport()
        let (client, _) = makeClient(store: store, transport: stub)
        stub.enqueue(status: 200, json: "[]")
        _ = try await client.tasks(status: .running)
        let req = try XCTUnwrap(stub.lastRequest)
        XCTAssertEqual(req.url?.path, "/v1/tasks")
        XCTAssertTrue(req.url?.query?.contains("status=running") == true)
    }

    func testEventsCursorQuery() async throws {
        let store = InMemoryTokenStore(TokenPair(deviceId: "d1", accessToken: "AT", refreshToken: "RT", expiresIn: 3600))
        let stub = StubTransport()
        let (client, _) = makeClient(store: store, transport: stub)
        stub.enqueue(status: 200, json: "[]")
        _ = try await client.events(taskId: "t-9", after: 5)
        let req = try XCTUnwrap(stub.lastRequest)
        XCTAssertEqual(req.url?.path, "/v1/tasks/t-9/events")
        XCTAssertTrue(req.url?.query?.contains("after=5") == true)
    }

    func test401TriggersRefreshAndRetriesOnce() async throws {
        let store = InMemoryTokenStore(TokenPair(deviceId: "d1", accessToken: "OLD", refreshToken: "RT", expiresIn: 3600))
        let stub = StubTransport()
        let (client, provider) = makeClient(store: store, transport: stub)

        // 1) first /v1/me → 401. 2) refresh endpoint → new tokens. 3) retried /v1/me → 200.
        stub.handler = { req in
            if req.url?.path == "/v1/auth/token/refresh" {
                let json = #"{"device_id":"d1","access_token":"NEW","refresh_token":"RT2","expires_in":3600}"#
                return StubTransport.Response(status: 200, body: Data(json.utf8))
            }
            return nil
        }
        stub.enqueue(status: 401, json: #"{"error":{"code":"token_expired","message":"expired"}}"#) // first /v1/me
        stub.enqueue(status: 200, json: #"{"user":{"id":"u1","created_at":"2026-12-02T12:00:00Z"}}"#) // retry /v1/me

        let me = try await client.me()
        XCTAssertEqual(me.user?.id, "u1")

        // The retried request carried the refreshed bearer and the provider cached it.
        let refreshed = await provider.currentAccessToken()
        XCTAssertEqual(refreshed, "NEW")
        // Last request to /v1/me used Bearer NEW.
        let meRequests = stub.requests.filter { $0.url?.path == "/v1/me" }
        XCTAssertEqual(meRequests.last?.value(forHTTPHeaderField: "Authorization"), "Bearer NEW")
        XCTAssertEqual(meRequests.count, 2) // exactly one retry
    }

    func testRefreshFailureSurfacesUnauthorizedAndClearsSession() async throws {
        let store = InMemoryTokenStore(TokenPair(deviceId: "d1", accessToken: "OLD", refreshToken: "RT", expiresIn: 3600))
        let stub = StubTransport()
        let (client, provider) = makeClient(store: store, transport: stub)
        stub.handler = { req in
            if req.url?.path == "/v1/auth/token/refresh" {
                return StubTransport.Response(status: 401, body: Data(#"{"error":{"code":"bad","message":"no"}}"#.utf8))
            }
            return nil
        }
        stub.enqueue(status: 401, json: #"{"error":{"code":"token_expired","message":"expired"}}"#)

        do {
            _ = try await client.me()
            XCTFail("expected unauthorized")
        } catch let error as APIError {
            XCTAssertEqual(error, .unauthorized)
        }
        let token = await provider.currentAccessToken()
        XCTAssertNil(token)  // session cleared → routes to onboarding
    }

    func testApprovalConflictMapsToConflict() async throws {
        let store = InMemoryTokenStore(TokenPair(deviceId: "d1", accessToken: "AT", refreshToken: "RT", expiresIn: 3600))
        let stub = StubTransport()
        let (client, _) = makeClient(store: store, transport: stub)
        stub.enqueue(status: 409, json: #"{"error":{"code":"approval_stale","message":"nonce used"}}"#)
        do {
            _ = try await client.decideApproval("a1", decision: .approved, nonce: "n1")
            XCTFail("expected conflict")
        } catch let error as APIError {
            guard case .conflict = error else { return XCTFail("expected .conflict, got \(error)") }
        }
    }

    func testPendingApprovalsListRequestAndDecode() async throws {
        let store = InMemoryTokenStore(TokenPair(deviceId: "d1", accessToken: "AT", refreshToken: "RT", expiresIn: 3600))
        let stub = StubTransport()
        let (client, _) = makeClient(store: store, transport: stub)
        stub.enqueue(status: 200, json: #"[{"id":"a1","task_id":"t1","action_summary":"git push ai/task-1 to origin","action_hash":"h","risk_level":"git_write","expires_at":"2099-01-01T00:00:00Z","nonce":"n1","decision":null,"decided_at":null}]"#)
        let approvals = try await client.pendingApprovals()
        XCTAssertEqual(approvals.map(\.id), ["a1"])
        XCTAssertTrue(approvals[0].isActionable())
        let req = try XCTUnwrap(stub.lastRequest)
        XCTAssertEqual(req.httpMethod, "GET")
        XCTAssertEqual(req.url?.path, "/v1/approvals")
        XCTAssertEqual(req.url?.query, "status=pending")
        XCTAssertEqual(req.value(forHTTPHeaderField: "Authorization"), "Bearer AT")
    }

    func testStartWorkerPairingIsAuthenticatedPostAndDecodesChallenge() async throws {
        let store = InMemoryTokenStore(TokenPair(deviceId: "d1", accessToken: "AT", refreshToken: "RT", expiresIn: 3600))
        let stub = StubTransport()
        let (client, _) = makeClient(store: store, transport: stub)
        stub.enqueue(status: 200, json: #"{"pairing_challenge":"wpc-abc123","expires_at":"2026-12-04T12:10:00Z"}"#)
        let start = try await client.startWorkerPairing()
        XCTAssertEqual(start.pairingChallenge, "wpc-abc123")
        let req = try XCTUnwrap(stub.lastRequest)
        XCTAssertEqual(req.httpMethod, "POST")
        XCTAssertEqual(req.url?.path, "/v1/workers/pair/start")
        XCTAssertEqual(req.value(forHTTPHeaderField: "Authorization"), "Bearer AT")
    }

    func testArtifactsListRequestAndDecode() async throws {
        let store = InMemoryTokenStore(TokenPair(deviceId: "d1", accessToken: "AT", refreshToken: "RT", expiresIn: 3600))
        let stub = StubTransport()
        let (client, _) = makeClient(store: store, transport: stub)
        stub.enqueue(status: 200, json: #"[{"id":"art-1","task_id":"t-7","kind":"diff","name":"patch.diff","size":42,"content_hash":"deadbeef","created_at":"2026-12-04T10:00:00Z"}]"#)
        let list = try await client.artifacts(taskId: "t-7")
        XCTAssertEqual(list.map(\.id), ["art-1"])
        XCTAssertEqual(list.first?.kind, .diff)
        XCTAssertEqual(list.first?.size, 42)
        let req = try XCTUnwrap(stub.lastRequest)
        XCTAssertEqual(req.httpMethod, "GET")
        XCTAssertEqual(req.url?.path, "/v1/tasks/t-7/artifacts")
        XCTAssertEqual(req.value(forHTTPHeaderField: "Authorization"), "Bearer AT")
    }

    func testArtifactTextFetchesRawBytesAsUTF8WithReplacement() async throws {
        let store = InMemoryTokenStore(TokenPair(deviceId: "d1", accessToken: "AT", refreshToken: "RT", expiresIn: 3600))
        let stub = StubTransport()
        let (client, _) = makeClient(store: store, transport: stub)
        // A valid patch line followed by an invalid UTF-8 byte: must not throw, must substitute U+FFFD.
        var bytes = Data("+added line\n".utf8)
        bytes.append(contentsOf: [0xFF])
        stub.enqueue(status: 200, data: bytes)
        let text = try await client.artifactText(taskId: "t-7", artifactId: "art-1")
        XCTAssertTrue(text.hasPrefix("+added line\n"))
        XCTAssertTrue(text.contains("\u{FFFD}"))
        let req = try XCTUnwrap(stub.lastRequest)
        XCTAssertEqual(req.httpMethod, "GET")
        XCTAssertEqual(req.url?.path, "/v1/tasks/t-7/artifacts/art-1")
        XCTAssertEqual(req.value(forHTTPHeaderField: "Authorization"), "Bearer AT")
        XCTAssertNil(req.httpBody)
    }

    func testArtifactTextNotFoundMapsToNotFound() async throws {
        let store = InMemoryTokenStore(TokenPair(deviceId: "d1", accessToken: "AT", refreshToken: "RT", expiresIn: 3600))
        let stub = StubTransport()
        let (client, _) = makeClient(store: store, transport: stub)
        stub.enqueue(status: 404, json: #"{"error":{"code":"not_found","message":"no such artifact"}}"#)
        do {
            _ = try await client.artifactText(taskId: "t-7", artifactId: "missing")
            XCTFail("expected notFound")
        } catch let error as APIError {
            XCTAssertEqual(error, .notFound)
        }
    }

    func testAssistantTurnRequestShapeAndDecode() async throws {
        let store = InMemoryTokenStore(TokenPair(deviceId: "d1", accessToken: "AT", refreshToken: "RT", expiresIn: 3600))
        let stub = StubTransport()
        let (client, _) = makeClient(store: store, transport: stub)
        stub.enqueue(status: 200, json: #"{"turn_id":"turn-1","conversation_id":"c-9","answer_text":"[mock] hello","proposed_task":null,"provider":"mock","model":"mock-1"}"#)

        let body = AssistantTurnRequest(clientRequestId: "req-7", text: "hello", conversationId: nil,
                                        locale: "en-US", source: .watch)
        let turn = try await client.assistantTurn(body)
        XCTAssertEqual(turn.conversationId, "c-9")
        XCTAssertEqual(turn.answerText, "[mock] hello")
        XCTAssertNil(turn.proposedTask)

        let req = try XCTUnwrap(stub.lastRequest)
        XCTAssertEqual(req.httpMethod, "POST")
        XCTAssertEqual(req.url?.path, "/v1/assistant/turns")
        XCTAssertEqual(req.value(forHTTPHeaderField: "Authorization"), "Bearer AT")
        XCTAssertEqual(req.value(forHTTPHeaderField: "Content-Type"), "application/json")
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: try XCTUnwrap(req.httpBody)) as? [String: Any])
        XCTAssertEqual(json["client_request_id"] as? String, "req-7")
        XCTAssertEqual(json["text"] as? String, "hello")
        XCTAssertEqual(json["source"] as? String, "watch")
        XCTAssertEqual(json["locale"] as? String, "en-US")
        XCTAssertNil(json["conversation_id"])   // absent, so the server creates the conversation
    }

    func testAssistantTurnCarriesConversationIdFromPhone() async throws {
        let store = InMemoryTokenStore(TokenPair(deviceId: "d1", accessToken: "AT", refreshToken: "RT", expiresIn: 3600))
        let stub = StubTransport()
        let (client, _) = makeClient(store: store, transport: stub)
        stub.enqueue(status: 200, json: #"{"turn_id":"turn-2","conversation_id":"c-1","answer_text":null,"proposed_task":{"task_type":"coding.request","project_id":"p-1","project_name":"backend","instruction":"run tests","requested_capabilities":["read_repo","run_tests"],"max_runtime_seconds":1800,"requires_review":true,"reason":"r"},"provider":"mock","model":"m"}"#)
        let turn = try await client.assistantTurn(AssistantTurnRequest(text: "run tests on backend",
                                                                        conversationId: "c-1", source: .phone))
        XCTAssertEqual(turn.proposedTask?.projectName, "backend")
        let req = try XCTUnwrap(stub.lastRequest)
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: try XCTUnwrap(req.httpBody)) as? [String: Any])
        XCTAssertEqual(json["conversation_id"] as? String, "c-1")
        XCTAssertEqual(json["source"] as? String, "phone")
    }

    func testConversationsListRequest() async throws {
        let store = InMemoryTokenStore(TokenPair(deviceId: "d1", accessToken: "AT", refreshToken: "RT", expiresIn: 3600))
        let stub = StubTransport()
        let (client, _) = makeClient(store: store, transport: stub)
        stub.enqueue(status: 200, json: #"[{"id":"c-2","created_at":"2026-12-04T12:00:00Z","last_message_at":"2026-12-04T12:30:00Z"}]"#)
        let list = try await client.conversations()
        XCTAssertEqual(list.map(\.id), ["c-2"])
        let req = try XCTUnwrap(stub.lastRequest)
        XCTAssertEqual(req.httpMethod, "GET")
        XCTAssertEqual(req.url?.path, "/v1/conversations")
        XCTAssertEqual(req.value(forHTTPHeaderField: "Authorization"), "Bearer AT")
        XCTAssertNil(req.httpBody)
    }

    // MARK: - Phase 6 (BUILD_SPEC §14): push token, worker pause/resume/remove, export, delete-me

    func testRegisterPushTokenIsPutWithPlatformAndEnvironment() async throws {
        let store = InMemoryTokenStore(TokenPair(deviceId: "d1", accessToken: "AT", refreshToken: "RT", expiresIn: 3600))
        let stub = StubTransport()
        let (client, _) = makeClient(store: store, transport: stub)
        stub.enqueue(status: 204)
        try await client.registerPushToken(deviceId: "d1", token: "0a1b2c", platform: .watchos, environment: .sandbox)
        let req = try XCTUnwrap(stub.lastRequest)
        XCTAssertEqual(req.httpMethod, "PUT")
        XCTAssertEqual(req.url?.path, "/v1/devices/d1/push-token")
        XCTAssertEqual(req.value(forHTTPHeaderField: "Authorization"), "Bearer AT")
        XCTAssertEqual(req.value(forHTTPHeaderField: "Content-Type"), "application/json")
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: try XCTUnwrap(req.httpBody)) as? [String: Any])
        XCTAssertEqual(json["token"] as? String, "0a1b2c")
        XCTAssertEqual(json["platform"] as? String, "watchos")
        XCTAssertEqual(json["environment"] as? String, "sandbox")
        XCTAssertEqual(json.count, 3)
    }

    func testRegisterPushTokenAcceptsEmpty200AndIOSPlatform() async throws {
        let store = InMemoryTokenStore(TokenPair(deviceId: "d1", accessToken: "AT", refreshToken: "RT", expiresIn: 3600))
        let stub = StubTransport()
        let (client, _) = makeClient(store: store, transport: stub)
        stub.enqueue(status: 200)
        try await client.registerPushToken(deviceId: "d1", token: "ff", platform: .ios, environment: .production)
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: try XCTUnwrap(stub.lastRequest?.httpBody)) as? [String: Any])
        XCTAssertEqual(json["platform"] as? String, "ios")
        XCTAssertEqual(json["environment"] as? String, "production")
    }

    func testUnregisterPushTokenIsDelete() async throws {
        let store = InMemoryTokenStore(TokenPair(deviceId: "d1", accessToken: "AT", refreshToken: "RT", expiresIn: 3600))
        let stub = StubTransport()
        let (client, _) = makeClient(store: store, transport: stub)
        stub.enqueue(status: 204)
        try await client.unregisterPushToken(deviceId: "d1")
        let req = try XCTUnwrap(stub.lastRequest)
        XCTAssertEqual(req.httpMethod, "DELETE")
        XCTAssertEqual(req.url?.path, "/v1/devices/d1/push-token")
        XCTAssertNil(req.httpBody)
    }

    func testPushTokenHexIsLowercaseTwoDigitsPerByte() {
        XCTAssertEqual(PushToken.hex(Data([0x00, 0x0a, 0xff, 0x10])), "000aff10")
        XCTAssertEqual(PushToken.hex(Data()), "")
    }

    func testWorkerPauseResumeRemoveRoutes() async throws {
        let store = InMemoryTokenStore(TokenPair(deviceId: "d1", accessToken: "AT", refreshToken: "RT", expiresIn: 3600))
        let stub = StubTransport()
        let (client, _) = makeClient(store: store, transport: stub)
        stub.enqueue(status: 204); stub.enqueue(status: 204); stub.enqueue(status: 204)
        try await client.pauseWorker("w-1")
        try await client.resumeWorker("w-1")
        try await client.removeWorker("w-1")
        XCTAssertEqual(stub.requests.map { $0.httpMethod }, ["POST", "POST", "DELETE"])
        XCTAssertEqual(stub.requests.map { $0.url?.path },
                       ["/v1/workers/w-1/pause", "/v1/workers/w-1/resume", "/v1/workers/w-1"])
        XCTAssertTrue(stub.requests.allSatisfy { $0.value(forHTTPHeaderField: "Authorization") == "Bearer AT" })
        XCTAssertTrue(stub.requests.allSatisfy { $0.httpBody == nil })
    }

    func testRemoveUnknownWorkerMapsToNotFound() async throws {
        let store = InMemoryTokenStore(TokenPair(deviceId: "d1", accessToken: "AT", refreshToken: "RT", expiresIn: 3600))
        let stub = StubTransport()
        let (client, _) = makeClient(store: store, transport: stub)
        stub.enqueue(status: 404, json: #"{"error":{"code":"not_found","message":"no such worker"}}"#)
        do {
            try await client.removeWorker("ghost")
            XCTFail("expected notFound")
        } catch let error as APIError {
            XCTAssertEqual(error, .notFound)
        }
    }

    func testExportMyDataReturnsRawJSONBytes() async throws {
        let store = InMemoryTokenStore(TokenPair(deviceId: "d1", accessToken: "AT", refreshToken: "RT", expiresIn: 3600))
        let stub = StubTransport()
        let (client, _) = makeClient(store: store, transport: stub)
        let doc = #"{"user":{"id":"u1"},"devices":[],"projects":[],"tasks":[]}"#
        stub.enqueue(status: 200, json: doc)
        let data = try await client.exportMyData()
        XCTAssertEqual(String(decoding: data, as: UTF8.self), doc)   // verbatim, so the shared file is the server's
        let req = try XCTUnwrap(stub.lastRequest)
        XCTAssertEqual(req.httpMethod, "GET")
        XCTAssertEqual(req.url?.path, "/v1/me/export")
        XCTAssertEqual(req.value(forHTTPHeaderField: "Accept"), "application/json")
        XCTAssertEqual(req.value(forHTTPHeaderField: "Authorization"), "Bearer AT")
        XCTAssertNil(req.httpBody)
    }

    func testDeleteMeIsAuthenticatedDelete() async throws {
        let store = InMemoryTokenStore(TokenPair(deviceId: "d1", accessToken: "AT", refreshToken: "RT", expiresIn: 3600))
        let stub = StubTransport()
        let (client, _) = makeClient(store: store, transport: stub)
        stub.enqueue(status: 204)
        try await client.deleteMe()
        let req = try XCTUnwrap(stub.lastRequest)
        XCTAssertEqual(req.httpMethod, "DELETE")
        XCTAssertEqual(req.url?.path, "/v1/me")
        XCTAssertEqual(req.value(forHTTPHeaderField: "Authorization"), "Bearer AT")
        XCTAssertNil(req.httpBody)
    }

    func testMultipartTranscriptionRequestShape() async throws {
        let store = InMemoryTokenStore(TokenPair(deviceId: "d1", accessToken: "AT", refreshToken: "RT", expiresIn: 3600))
        let stub = StubTransport()
        let (client, _) = makeClient(store: store, transport: stub)
        stub.enqueue(status: 200, json: #"{"transcript":"hello world","locale":"en-US","confidence":0.97}"#)
        let result = try await client.transcribe(audioData: Data("fake".utf8), filename: "clip.m4a", locale: "en-US")
        XCTAssertEqual(result.transcript, "hello world")
        let req = try XCTUnwrap(stub.lastRequest)
        XCTAssertEqual(req.url?.path, "/v1/audio/transcriptions")
        XCTAssertTrue(req.value(forHTTPHeaderField: "Content-Type")?.hasPrefix("multipart/form-data; boundary=") == true)
    }
}
