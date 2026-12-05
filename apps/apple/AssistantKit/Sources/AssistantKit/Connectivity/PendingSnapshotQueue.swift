import Foundation

/// Pure, testable queue for the "snapshot pushed before WCSession activation" case
/// (BUILD_SPEC §14 Apple polish). `updateApplicationContext` is latest-state-only, so holding more
/// than the newest snapshot would be pointless: a push before activation replaces any earlier
/// pending snapshot, and `drain()` hands the newest one to `activationDidCompleteWith`.
public struct PendingSnapshotQueue: Sendable, Equatable {
    public private(set) var pending: WatchSnapshot?

    public init() {}

    /// Returns the snapshot to send right now when the session is activated; otherwise keeps it
    /// (replacing an older pending one) and returns nil.
    public mutating func enqueueOrSend(_ snapshot: WatchSnapshot, isActivated: Bool) -> WatchSnapshot? {
        if isActivated {
            pending = nil
            return snapshot
        }
        pending = snapshot
        return nil
    }

    /// Takes the pending snapshot (if any) so the caller can send it after activation completes.
    public mutating func drain() -> WatchSnapshot? {
        defer { pending = nil }
        return pending
    }
}
