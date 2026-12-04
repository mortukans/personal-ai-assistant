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

    func testUnknownEventTypeDoesNotCrash() throws {
        let json = #"{"event_id":"e","task_id":"t","sequence":99,"type":"task.future_thing","occurred_at":"2026-12-02T12:00:00Z"}"#
        let event = try Wire.decoder.decode(Event.self, from: Data(json.utf8))
        XCTAssertEqual(event.type, .unknown("task.future_thing"))
        XCTAssertEqual(event.sequence, 99)
    }
}
