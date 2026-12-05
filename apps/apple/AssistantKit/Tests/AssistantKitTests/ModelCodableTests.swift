import XCTest
@testable import AssistantKit

/// Codable round-trips against the contract fixtures (contracts/fixtures). These guard that the
/// Swift types decode the exact wire shapes and enum raw values from the OpenAPI contract.
final class ModelCodableTests: XCTestCase {

    func testCodingResultDecodesFixture() throws {
        let data = try Fixture.data("coding-result.example.json")
        let result = try Wire.decoder.decode(CodingResult.self, from: data)
        XCTAssertEqual(result.taskId, "t-1b2c3d4e")
        XCTAssertEqual(result.status, .completed)
        XCTAssertEqual(result.branch, "ai/task-1b2c3d4e")
        XCTAssertEqual(result.filesChanged, ["tests/test_example.py", "app/dates.py"])
        XCTAssertEqual(result.testResults?.first?.exitCode, 0)
        XCTAssertEqual(result.testResults?.first?.isGreen, true)
        XCTAssertEqual(result.commitCreated, false)
        XCTAssertEqual(result.pushed, false)
        XCTAssertNil(result.error)
        // Artifact ids are plain ids now (diff first, then logs) — no `diff-ref:` placeholder.
        XCTAssertEqual(result.artifacts?.count, 2)
        XCTAssertEqual(result.artifacts?.first, "7c1e2a3b-4d5f-4a6b-8c7d-9e0f1a2b3c4d")
        XCTAssertFalse(result.artifacts?.contains { $0.hasPrefix("diff-ref:") } ?? true)
    }

    func testTaskDetailDecodesArtifactsAndIdentifiesDiffByKind() throws {
        let json = #"{"id":"t-1","task_type":"coding.request","state":"completed","project_id":"p1","worker_id":"w1","instruction":"fix","requested_capabilities":["read_repo"],"created_at":"2026-12-02T12:00:00Z","updated_at":"2026-12-02T12:05:00Z","latest_sequence":8,"branch":"ai/task-t-1-a1","artifacts":[{"id":"art-log","task_id":"t-1","kind":"log","name":"unit-tests.log","size":120,"created_at":"2026-12-02T12:04:00Z"},{"id":"art-diff","task_id":"t-1","kind":"diff","name":"patch.diff","size":512,"content_hash":"ab12","created_at":"2026-12-02T12:04:30Z"},{"id":"art-new","task_id":"t-1","kind":"coverage","name":"cov.txt","size":1,"created_at":"2026-12-02T12:04:31Z"}]}"#
        let detail = try Wire.decoder.decode(TaskDetail.self, from: Data(json.utf8))
        XCTAssertEqual(detail.artifacts.count, 3)
        XCTAssertEqual(detail.diffArtifact?.id, "art-diff")
        XCTAssertEqual(detail.diffArtifact?.name, "patch.diff")
        XCTAssertEqual(detail.diffArtifact?.contentHash, "ab12")
        XCTAssertEqual(detail.logArtifacts.map(\.id), ["art-log"])
        XCTAssertNil(detail.artifacts[0].contentHash)
        // Unknown kinds decode without failing the whole detail.
        XCTAssertEqual(detail.artifacts[2].kind, .unknown("coverage"))
        XCTAssertEqual(detail.artifacts[2].kind.rawValue, "coverage")
        // Not sent by the backend today → nil, so Retry falls back to the contract defaults.
        XCTAssertNil(detail.maxRuntimeSeconds)
        XCTAssertNil(detail.requiresReview)
        // Round-trip keeps the artifact list.
        let again = try Wire.decoder.decode(TaskDetail.self, from: Wire.encoder.encode(detail))
        XCTAssertEqual(again, detail)
    }

    func testTaskDetailArtifactsDefaultEmptyWhenAbsent() throws {
        let json = #"{"id":"t-2","task_type":"coding.request","state":"running","project_id":null,"worker_id":null,"instruction":"fix","requested_capabilities":[],"created_at":"2026-12-02T12:00:00Z","updated_at":"2026-12-02T12:00:00Z","max_runtime_seconds":600,"requires_review":false}"#
        let detail = try Wire.decoder.decode(TaskDetail.self, from: Data(json.utf8))
        XCTAssertTrue(detail.artifacts.isEmpty)
        XCTAssertNil(detail.diffArtifact)
        XCTAssertEqual(detail.maxRuntimeSeconds, 600)
        XCTAssertEqual(detail.requiresReview, false)
    }

    func testArtifactKindRawValuesMatchContract() {
        XCTAssertEqual(ArtifactMeta.Kind(rawValue: "diff"), .diff)
        XCTAssertEqual(ArtifactMeta.Kind(rawValue: "log"), .log)
        XCTAssertEqual(ArtifactMeta.Kind(rawValue: "result"), .result)
        XCTAssertEqual(ArtifactMeta.Kind.diff.rawValue, "diff")
        XCTAssertEqual(ArtifactMeta.Kind.log.rawValue, "log")
    }

    func testCodingResultRoundTripsStably() throws {
        let data = try Fixture.data("coding-result.example.json")
        let decoded = try Wire.decoder.decode(CodingResult.self, from: data)
        let reencoded = try Wire.encoder.encode(decoded)
        let again = try Wire.decoder.decode(CodingResult.self, from: reencoded)
        XCTAssertEqual(decoded, again)
    }

    func testEventStreamDecodesFixtureInOrder() throws {
        let data = try Fixture.data("event-stream.example.json")
        let events = try Wire.decoder.decode([Event].self, from: data)
        XCTAssertEqual(events.count, 8)
        XCTAssertEqual(events.map(\.sequence), Array(1...8))
        XCTAssertEqual(events.first?.type, .created)
        XCTAssertEqual(events.last?.type, .completed)
        // Payload access on the test-run event.
        let testRun = events.first { $0.type == .testRunCompleted }
        XCTAssertEqual(testRun?.payload?["passed"]?.intValue, 12)
        XCTAssertEqual(testRun?.payload?["failed"]?.intValue, 0)
        // task.diff.ready carries the real artifact id + files (BUILD_SPEC §11).
        let diffReady = events.first { $0.type == .diffReady }
        XCTAssertEqual(diffReady?.payload?["artifact_id"]?.stringValue, "7c1e2a3b-4d5f-4a6b-8c7d-9e0f1a2b3c4d")
        XCTAssertEqual(diffReady?.payload?["files"]?.arrayValue?.count, 2)
    }

    func testTaskCreateDecodesFixture() throws {
        let data = try Fixture.data("task-create.example.json")
        let create = try Wire.decoder.decode(TaskCreate.self, from: data)
        XCTAssertEqual(create.clientRequestId, "b1d9f4e2-5a3c-4c1e-9f2a-7c8d6e5f4a3b")
        XCTAssertEqual(create.taskType, .codingRequest)
        XCTAssertEqual(create.requestedCapabilities, [.readRepo, .editBranch, .runTests])
        XCTAssertEqual(create.maxRuntimeSeconds, 1800)
        XCTAssertTrue(create.requiresReview)
    }

    func testEnumRawValuesMatchContract() {
        XCTAssertEqual(TaskState.awaitingApproval.rawValue, "awaiting_approval")
        XCTAssertEqual(TaskType.codingRequest.rawValue, "coding.request")
        XCTAssertEqual(Capability.gitPush.rawValue, "git_push")
        XCTAssertEqual(RiskClass.externalSend.rawValue, "external_send")
        XCTAssertEqual(EventType(rawValue: "task.test_run.completed").rawValue, "task.test_run.completed")
    }

    func testCapabilityRiskMappingMatchesSpec() {
        XCTAssertEqual(Capability.readRepo.riskClass, .readOnly)
        XCTAssertEqual(Capability.editBranch.riskClass, .workspaceEdit)
        XCTAssertEqual(Capability.formatCode.riskClass, .workspaceEdit)
        XCTAssertEqual(Capability.runTests.riskClass, .localTest)
        XCTAssertEqual(Capability.runBuild.riskClass, .localTest)
        XCTAssertEqual(Capability.networkAccess.riskClass, .networkAccess)
        XCTAssertEqual(Capability.gitCommit.riskClass, .gitWrite)
        XCTAssertEqual(Capability.gitPush.riskClass, .gitWrite)
        XCTAssertTrue(Capability.gitPush.requiresFreshApproval)
        // Ascending comparability.
        XCTAssertTrue(RiskClass.readOnly < RiskClass.gitWrite)
        XCTAssertTrue(RiskClass.gitWrite < RiskClass.destructive)
    }

    func testApprovalDenyOnExpiry() {
        let now = Date(timeIntervalSince1970: 1_000_000)
        let live = Approval(id: "a1", taskId: "t1", actionSummary: "git push ai/task-1b2c to origin",
                            actionHash: "h", riskLevel: .gitWrite, expiresAt: now.addingTimeInterval(60),
                            nonce: "n1")
        XCTAssertTrue(live.isActionable(asOf: now))
        XCTAssertFalse(live.isActionable(asOf: now.addingTimeInterval(61)))   // deny on expiry
        let decided = Approval(id: "a2", taskId: "t1", actionSummary: "x", actionHash: "h",
                               riskLevel: .gitWrite, expiresAt: now.addingTimeInterval(60),
                               nonce: "n2", decision: .approved, decidedAt: now, decidedBy: "d1")
        XCTAssertFalse(decided.isActionable(asOf: now))                       // already decided
    }

    // MARK: - Phase 5 (BUILD_SPEC §13): assistant turns, proposed tasks, last_approval

    func testAssistantTurnAnswerDecodesWithNullProposedTask() throws {
        let json = #"{"turn_id":"turn-1","conversation_id":"c-1","answer_text":"It is 3pm.","proposed_task":null,"provider":"mock","model":"mock-1"}"#
        let turn = try Wire.decoder.decode(AssistantTurn.self, from: Data(json.utf8))
        XCTAssertEqual(turn.turnId, "turn-1")
        XCTAssertEqual(turn.conversationId, "c-1")
        XCTAssertEqual(turn.answerText, "It is 3pm.")
        XCTAssertNil(turn.proposedTask)
        XCTAssertEqual(turn.provider, "mock")
        XCTAssertEqual(turn.model, "mock-1")
        let again = try Wire.decoder.decode(AssistantTurn.self, from: Wire.encoder.encode(turn))
        XCTAssertEqual(again, turn)
    }

    func testAssistantTurnProposedTaskDecodesAndRoundTrips() throws {
        let json = #"{"turn_id":"turn-2","conversation_id":"c-1","answer_text":null,"proposed_task":{"task_type":"coding.request","project_id":"p-1","project_name":"backend","instruction":"run tests on backend","requested_capabilities":["read_repo","edit_branch","run_tests"],"max_runtime_seconds":1800,"requires_review":true,"reason":"names project backend and asks to run tests"},"provider":"mock","model":"mock-1"}"#
        let turn = try Wire.decoder.decode(AssistantTurn.self, from: Data(json.utf8))
        XCTAssertNil(turn.answerText)
        let proposed = try XCTUnwrap(turn.proposedTask)
        XCTAssertEqual(proposed.taskType, .codingRequest)
        XCTAssertEqual(proposed.projectId, "p-1")
        XCTAssertEqual(proposed.projectName, "backend")
        XCTAssertEqual(proposed.instruction, "run tests on backend")
        XCTAssertEqual(proposed.requestedCapabilities, [.readRepo, .editBranch, .runTests])
        XCTAssertEqual(proposed.maxRuntimeSeconds, 1800)
        XCTAssertTrue(proposed.requiresReview)
        XCTAssertEqual(proposed.reason, "names project backend and asks to run tests")
        XCTAssertEqual(proposed.displayLine, "backend: run tests on backend")
        let again = try Wire.decoder.decode(AssistantTurn.self, from: Wire.encoder.encode(turn))
        XCTAssertEqual(again, turn)
    }

    func testTaskCreateFromProposedTaskMintsOwnClientRequestId() throws {
        let proposed = ProposedTask(projectId: "p-1", projectName: "backend", instruction: "fix the date test",
                                    requestedCapabilities: [.readRepo, .editBranch], maxRuntimeSeconds: 600,
                                    requiresReview: false, reason: "r")
        let a = TaskCreate(from: proposed)
        let b = TaskCreate(from: proposed)
        XCTAssertNotEqual(a.clientRequestId, b.clientRequestId)   // fresh key per confirmation
        XCTAssertEqual(a.projectId, "p-1")
        XCTAssertNil(a.workerId)
        XCTAssertEqual(a.taskType, .codingRequest)
        XCTAssertEqual(a.instruction, "fix the date test")
        XCTAssertEqual(a.requestedCapabilities, [.readRepo, .editBranch])
        XCTAssertEqual(a.maxRuntimeSeconds, 600)
        XCTAssertFalse(a.requiresReview)
        let pinned = TaskCreate(from: proposed, clientRequestId: "req-9", workerId: "w-1")
        XCTAssertEqual(pinned.clientRequestId, "req-9")
        XCTAssertEqual(pinned.workerId, "w-1")
        // Wire shape: snake_case keys, no turn id anywhere.
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: Wire.encoder.encode(pinned)) as? [String: Any])
        XCTAssertEqual(json["client_request_id"] as? String, "req-9")
        XCTAssertEqual(json["project_id"] as? String, "p-1")
        XCTAssertEqual(json["task_type"] as? String, "coding.request")
        XCTAssertNil(json["turn_id"])
    }

    func testTaskDetailDecodesLastApprovalWithDecidedBy() throws {
        let json = #"{"id":"t-5","task_type":"coding.request","state":"running","project_id":"p1","worker_id":"w1","instruction":"push it","requested_capabilities":["git_push"],"created_at":"2026-12-04T12:00:00Z","updated_at":"2026-12-04T12:05:00Z","pending_approval":null,"last_approval":{"id":"a9","task_id":"t-5","action_summary":"git push origin ai/task-t-5-a1","action_hash":"h9","risk_level":"git_write","expires_at":"2026-12-04T12:10:00Z","nonce":"n9","decision":"rejected","decided_at":"2026-12-04T12:04:00Z","decided_by":"d-phone"}}"#
        let detail = try Wire.decoder.decode(TaskDetail.self, from: Data(json.utf8))
        XCTAssertNil(detail.pendingApproval)
        let last = try XCTUnwrap(detail.lastApproval)
        XCTAssertEqual(last.decision, .rejected)
        XCTAssertEqual(last.decidedBy, "d-phone")
        XCTAssertNotNil(last.decidedAt)
        XCTAssertTrue(last.isDecided)
        XCTAssertEqual(last.actionSummary, "git push origin ai/task-t-5-a1")
        // A rejection returns the task to `running`, not `failed` (BUILD_SPEC §13).
        XCTAssertEqual(detail.task.state, .running)
        let again = try Wire.decoder.decode(TaskDetail.self, from: Wire.encoder.encode(detail))
        XCTAssertEqual(again, detail)
    }

    func testTaskDetailLastApprovalAbsentIsNil() throws {
        let json = #"{"id":"t-6","task_type":"coding.request","state":"queued","project_id":null,"worker_id":null,"instruction":"x","requested_capabilities":[],"created_at":"2026-12-04T12:00:00Z","updated_at":"2026-12-04T12:00:00Z"}"#
        let detail = try Wire.decoder.decode(TaskDetail.self, from: Data(json.utf8))
        XCTAssertNil(detail.lastApproval)
    }

    func testConversationSummaryDecodes() throws {
        let json = #"[{"id":"c-2","created_at":"2026-12-04T12:00:00Z","last_message_at":"2026-12-04T12:30:00Z"},{"id":"c-1","created_at":"2026-12-03T12:00:00Z","last_message_at":null}]"#
        let list = try Wire.decoder.decode([ConversationSummary].self, from: Data(json.utf8))
        XCTAssertEqual(list.map(\.id), ["c-2", "c-1"])
        XCTAssertNotNil(list[0].lastMessageAt)
        XCTAssertNil(list[1].lastMessageAt)
    }

    // MARK: - Phase 6 (BUILD_SPEC §14): Worker.paused, Device.public_key_fingerprint

    func testWorkerPausedDecodesAndDefaultsToFalseWhenAbsent() throws {
        let paused = #"{"id":"w1","name":"PC","platform":"windows","capabilities":["read_repo"],"last_heartbeat":"2026-12-04T12:00:00Z","online":true,"revoked_at":null,"paused":true}"#
        let w = try Wire.decoder.decode(Worker.self, from: Data(paused.utf8))
        XCTAssertTrue(w.paused)
        XCTAssertTrue(w.isOnline())      // paused workers still heartbeat
        XCTAssertTrue(w.isActive)

        let legacy = #"{"id":"w2","name":"Old","platform":"macos","capabilities":[],"last_heartbeat":null,"online":null,"revoked_at":null}"#
        let old = try Wire.decoder.decode(Worker.self, from: Data(legacy.utf8))
        XCTAssertFalse(old.paused, "older backends omit `paused`; must default to false")

        // Round trip keeps the flag and encodes the contract key.
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: Wire.encoder.encode(w)) as? [String: Any])
        XCTAssertEqual(json["paused"] as? Bool, true)
        XCTAssertEqual(try Wire.decoder.decode(Worker.self, from: Wire.encoder.encode(w)), w)
    }

    func testDevicePublicKeyFingerprintIsOptional() throws {
        let withFP = #"{"id":"d1","type":"iphone","name":"My iPhone","last_seen_at":"2026-12-04T12:00:00Z","revoked_at":null,"public_key_fingerprint":"0123456789abcdef"}"#
        let d = try Wire.decoder.decode(Device.self, from: Data(withFP.utf8))
        XCTAssertEqual(d.publicKeyFingerprint, "0123456789abcdef")
        XCTAssertTrue(d.isActive)

        let devBootstrap = #"{"id":"d0","type":"iphone","name":"dev","last_seen_at":null,"revoked_at":null,"public_key_fingerprint":null}"#
        XCTAssertNil(try Wire.decoder.decode(Device.self, from: Data(devBootstrap.utf8)).publicKeyFingerprint)

        let legacy = #"{"id":"d2","type":"watch","name":"Watch","last_seen_at":null,"revoked_at":null}"#
        XCTAssertNil(try Wire.decoder.decode(Device.self, from: Data(legacy.utf8)).publicKeyFingerprint)
        XCTAssertEqual(try Wire.decoder.decode(Device.self, from: Wire.encoder.encode(d)), d)
    }

    func testUnknownEventTypeDoesNotCrash() throws {
        let json = #"{"event_id":"e","task_id":"t","sequence":99,"type":"task.future_thing","occurred_at":"2026-12-02T12:00:00Z"}"#
        let event = try Wire.decoder.decode(Event.self, from: Data(json.utf8))
        XCTAssertEqual(event.type, .unknown("task.future_thing"))
        XCTAssertEqual(event.sequence, 99)
    }
}
