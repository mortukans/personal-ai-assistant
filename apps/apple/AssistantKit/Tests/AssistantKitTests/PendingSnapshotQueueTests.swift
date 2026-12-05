import XCTest
@testable import AssistantKit

/// BUILD_SPEC §14: a snapshot pushed before WCSession activation completes must be queued and sent
/// from `activationDidCompleteWith`, never dropped. Pure queue logic; no WatchConnectivity needed.
final class PendingSnapshotQueueTests: XCTestCase {

    private func snap(_ n: Int) -> WatchSnapshot {
        WatchSnapshot(generatedAt: Date(timeIntervalSince1970: TimeInterval(n)), pendingApprovalCount: n)
    }

    func testPushBeforeActivationIsQueuedAndFlushedAfter() {
        var q = PendingSnapshotQueue()
        XCTAssertNil(q.enqueueOrSend(snap(1), isActivated: false))   // not sent yet
        XCTAssertEqual(q.pending?.pendingApprovalCount, 1)
        XCTAssertEqual(q.drain()?.pendingApprovalCount, 1)          // activation completes → sent
        XCTAssertNil(q.pending)
        XCTAssertNil(q.drain())                                      // nothing left
    }

    func testOnlyTheNewestSnapshotIsKeptWhileWaiting() {
        var q = PendingSnapshotQueue()
        _ = q.enqueueOrSend(snap(1), isActivated: false)
        _ = q.enqueueOrSend(snap(2), isActivated: false)
        XCTAssertEqual(q.drain()?.pendingApprovalCount, 2, "updateApplicationContext is latest-state-only")
    }

    func testPushAfterActivationSendsImmediatelyAndClearsAnyPending() {
        var q = PendingSnapshotQueue()
        _ = q.enqueueOrSend(snap(1), isActivated: false)
        let sent = q.enqueueOrSend(snap(2), isActivated: true)
        XCTAssertEqual(sent?.pendingApprovalCount, 2)
        XCTAssertNil(q.pending, "a newer snapshot went out; the stale pending one must not follow it")
        XCTAssertNil(q.drain())
    }

    func testPublisherHasNoPendingOnAHostWithoutWatchConnectivity() {
        // On the macOS test host WCSession is unavailable/unsupported; push must be a safe no-op.
        let publisher = WatchSnapshotPublisher()
        publisher.push(snap(1))
        publisher.flushPending(activated: true)
        XCTAssertFalse(publisher.hasPending)
    }
}
