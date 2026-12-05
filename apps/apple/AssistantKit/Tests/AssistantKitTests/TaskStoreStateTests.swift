import XCTest
@testable import AssistantKit

/// View-model state transitions: drafted → submitted → executing → succeeded / failed, plus the
/// "no false success" invariant (a completed task with a non-verified result is NOT reported green).
@MainActor
final class TaskStoreStateTests: XCTestCase {

    private func task(_ id: String, _ state: TaskState) -> String {
        #"{"id":"\#(id)","task_type":"coding.request","state":"\#(state.rawValue)","project_id":"p1","worker_id":"w1","instruction":"fix","requested_capabilities":["read_repo","edit_branch"],"created_at":"2026-12-02T12:00:00Z","updated_at":"2026-12-02T12:00:0\#(Int.random(in: 1...9))Z"}"#
    }

    private func makeStore(_ stub: StubTransport) -> TaskStore {
        let config = AppConfig(baseURL: URL(string: "http://localhost:8077")!)
        let store = InMemoryTokenStore(TokenPair(deviceId: "d1", accessToken: "AT", refreshToken: "RT", expiresIn: 3600))
        let provider = TokenProvider(store: store, baseURL: config.baseURL, transport: stub)
        let client = APIClient(config: config, tokens: provider, transport: stub)
        return TaskStore(client: client)
    }

    func testLifecycleProgression() async {
        let stub = StubTransport()
        let taskStore = makeStore(stub)

        // Submit → server confirms as `created` (submitted lifecycle).
        stub.enqueue(status: 201, json: task("t-1", .created))
        let outcome = await taskStore.submit(TaskCreate(clientRequestId: "r1", taskType: .codingRequest, instruction: "fix"))
        XCTAssertEqual(outcome, .submitted(id: "t-1"))
        XCTAssertTrue(outcome.isConfirmedByServer)
        XCTAssertNil(taskStore.drafts["r1"])            // draft cleared on confirmation
        XCTAssertEqual(taskStore.lifecycle(for: "t-1"), .submitted)

        // Detail says running → executing. (taskDetail then events.)
        stub.enqueue(status: 200, json: task("t-1", .running))
        stub.enqueue(status: 200, json: "[]")           // events
        await taskStore.loadDetail("t-1")
        XCTAssertEqual(taskStore.lifecycle(for: "t-1"), .executing)

        // Detail says completed + verified result → succeeded.
        let detailCompleted = #"{"id":"t-1","task_type":"coding.request","state":"completed","project_id":"p1","worker_id":"w1","instruction":"fix","requested_capabilities":["read_repo"],"created_at":"2026-12-02T12:00:00Z","updated_at":"2026-12-02T12:05:00Z","latest_sequence":8,"branch":"ai/task-t1","result":{"task_id":"t-1","status":"completed","branch":"ai/task-t1","files_changed":["a.py"],"test_results":[{"command_id":"unit","passed":3,"failed":0,"exit_code":0}],"review_required":true,"commit_created":false,"pushed":false,"error":null}}"#
        stub.enqueue(status: 200, json: detailCompleted)
        stub.enqueue(status: 200, json: "[]")
        await taskStore.loadDetail("t-1")
        XCTAssertEqual(taskStore.lifecycle(for: "t-1"), .succeeded)
        XCTAssertNotNil(taskStore.verifiedOutcome(for: "t-1"))
        XCTAssertEqual(taskStore.verifiedOutcome(for: "t-1")?.status, .completed)
    }

    func testNoFalseSuccessWhenResultNotVerified() async {
        let stub = StubTransport()
        let taskStore = makeStore(stub)
        // Task state completed, but the result object reports failed → must NOT be green.
        let mismatched = #"{"id":"t-2","task_type":"coding.request","state":"completed","project_id":"p1","worker_id":"w1","instruction":"fix","requested_capabilities":["read_repo"],"created_at":"2026-12-02T12:00:00Z","updated_at":"2026-12-02T12:05:00Z","result":{"task_id":"t-2","status":"failed","error":"tests still red"}}"#
        stub.enqueue(status: 200, json: mismatched)
        stub.enqueue(status: 200, json: "[]")
        await taskStore.loadDetail("t-2")
        XCTAssertNil(taskStore.verifiedOutcome(for: "t-2"), "A completed task with a failed result must not be reported as success")
    }

    func testEventMergeIsLosslessAndDeduped() async {
        let stub = StubTransport()
        let taskStore = makeStore(stub)
        let events = try! Wire.decoder.decode([Event].self, from: Fixture.data("event-stream.example.json"))
        // Merge in two overlapping batches; sequence is the dedupe key.
        taskStore.merge(events: Array(events.prefix(5)), for: "t-1b2c3d4e")
        taskStore.merge(events: Array(events.suffix(5)), for: "t-1b2c3d4e")  // overlaps seq 4,5
        let merged = taskStore.eventsByID["t-1b2c3d4e"] ?? []
        XCTAssertEqual(merged.map(\.sequence), Array(1...8))
        XCTAssertEqual(taskStore.lastSequence(for: "t-1b2c3d4e"), 8)
    }

    func testFilteredRefreshMergesWithoutClobberingUnfilteredList() async {
        // Review finding 3.1: a status-filtered refresh must never replace the full list.
        let stub = StubTransport()
        let taskStore = makeStore(stub)
        stub.enqueue(status: 200, json: "[\(task("t-1", .running)),\(task("t-2", .completed))]")
        await taskStore.refreshTasks()
        XCTAssertEqual(Set(taskStore.tasks.map(\.id)), ["t-1", "t-2"])

        // Filtered fetch returns only running tasks, with t-1 now awaiting approval... merged in.
        stub.enqueue(status: 200, json: "[\(task("t-1", .awaitingApproval))]")
        await taskStore.refreshTasks(status: .awaitingApproval)
        XCTAssertEqual(Set(taskStore.tasks.map(\.id)), ["t-1", "t-2"], "t-2 must survive a filtered refresh")
        XCTAssertEqual(taskStore.tasks.first { $0.id == "t-1" }?.state, .awaitingApproval)
        XCTAssertTrue(stub.lastRequest?.url?.query?.contains("status=awaiting_approval") == true)
    }

    func testLocalFilterNeverTouchesTheUnfilteredList() async {
        // BUILD_SPEC §14: TasksView's filter is local over the unfiltered store (no server call).
        let stub = StubTransport()
        let taskStore = makeStore(stub)
        stub.enqueue(status: 200, json: "[\(task("t-1", .running)),\(task("t-2", .completed)),\(task("t-3", .running))]")
        await taskStore.refreshTasks()
        let requestsBefore = stub.requests.count

        XCTAssertEqual(Set(taskStore.tasks(filteredBy: .running).map(\.id)), ["t-1", "t-3"])
        XCTAssertEqual(taskStore.tasks(filteredBy: .completed).map(\.id), ["t-2"])
        XCTAssertTrue(taskStore.tasks(filteredBy: .failed).isEmpty)
        XCTAssertEqual(taskStore.tasks(filteredBy: nil), taskStore.tasks)
        XCTAssertEqual(Set(taskStore.tasks.map(\.id)), ["t-1", "t-2", "t-3"], "filtering must not mutate the list")
        XCTAssertEqual(stub.requests.count, requestsBefore, "filtering must not hit the network")
    }

    func testIsTerminalPrefersDetailOverList() async {
        let stub = StubTransport()
        let taskStore = makeStore(stub)
        stub.enqueue(status: 200, json: "[\(task("t-3", .running))]")
        await taskStore.refreshTasks()
        XCTAssertFalse(taskStore.isTerminal("t-3"))
        XCTAssertFalse(taskStore.isTerminal("unknown"))
        stub.enqueue(status: 200, json: task("t-3", .failed))   // detail
        stub.enqueue(status: 200, json: "[]")                    // events
        await taskStore.loadDetail("t-3")
        XCTAssertTrue(taskStore.isTerminal("t-3"), "the streaming loop stops once the detail is terminal")
    }

    func testOfflineSubmitKeepsDraftAndReportsNoSubmission() async {
        // WATCH-02: offline submission must not claim success, and nothing is lost.
        let offline = OfflineTransport()
        let config = AppConfig(baseURL: URL(string: "http://localhost:8077")!)
        let store = InMemoryTokenStore(TokenPair(deviceId: "d1", accessToken: "AT", refreshToken: "RT", expiresIn: 3600))
        let provider = TokenProvider(store: store, baseURL: config.baseURL, transport: offline)
        let client = APIClient(config: config, tokens: provider, transport: offline)
        let taskStore = TaskStore(client: client)

        let outcome = await taskStore.submit(
            TaskCreate(clientRequestId: "r-off", taskType: .assistantQuery, instruction: "hi"),
            allowLocalQueue: true)
        XCTAssertEqual(outcome, .queuedLocally(clientRequestId: "r-off"))
        XCTAssertFalse(outcome.isConfirmedByServer)
        XCTAssertNotNil(taskStore.drafts["r-off"], "offline draft is retained for retry, never dropped")
        XCTAssertFalse(taskStore.tasks.contains { $0.id == "r-off" })
    }
}
