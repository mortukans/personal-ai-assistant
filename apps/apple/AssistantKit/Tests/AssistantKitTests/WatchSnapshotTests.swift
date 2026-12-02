import XCTest
@testable import AssistantKit

/// The opportunistic WC snapshot must survive the application-context round trip and report its own
/// staleness (so the watch never trusts it as live truth).
final class WatchSnapshotTests: XCTestCase {

    func testApplicationContextRoundTrip() throws {
        let original = WatchSnapshot(
            generatedAt: Date(timeIntervalSince1970: 1_700_000_000),
            pendingApprovalCount: 2,
            recentTasks: [.init(id: "t-1", title: "Fix tests", state: .running,
                                updatedAt: Date(timeIntervalSince1970: 1_700_000_000))],
            workerOnline: true)
        let context = try original.asApplicationContext()
        let restored = try XCTUnwrap(WatchSnapshot.from(applicationContext: context))
        XCTAssertEqual(restored.pendingApprovalCount, 2)
        XCTAssertEqual(restored.recentTasks.first?.state, .running)
        XCTAssertEqual(restored.workerOnline, true)
    }

    func testStalenessWindow() {
        let snap = WatchSnapshot(generatedAt: Date(timeIntervalSince1970: 1000))
        XCTAssertTrue(snap.isStale(asOf: Date(timeIntervalSince1970: 1000 + 300)))
        XCTAssertFalse(snap.isStale(asOf: Date(timeIntervalSince1970: 1000 + 30)))
    }

    func testWorkerOnlineStaleness() {
        let base = Date(timeIntervalSince1970: 2000)
        let fresh = Worker(id: "w", name: "PC", platform: "macOS", capabilities: [],
                           lastHeartbeat: base, online: nil, revokedAt: nil)
        XCTAssertTrue(fresh.isOnline(asOf: base.addingTimeInterval(30)))
        XCTAssertFalse(fresh.isOnline(asOf: base.addingTimeInterval(120)))
    }
}
