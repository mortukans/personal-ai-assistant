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
        XCTAssertEqual(result.diffArtifactRef, "diff-ref:9c1a...")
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
