import Foundation
#if canImport(WatchConnectivity)
import WatchConnectivity
#endif

/// Phone-side (and watch-side, if ever needed) helper to push the latest snapshot over the
/// opportunistic WatchConnectivity channel using `updateApplicationContext` ("latest state only").
///
/// This is a convenience, never the data path: the watch always re-fetches authoritative state from
/// the backend. The call is a no-op when WatchConnectivity is unavailable (e.g. macOS test host) or
/// no counterpart is active, so it is always safe to call.
///
/// A snapshot pushed before `WCSession.activationState == .activated` is queued (newest only) and
/// sent from the delegate's `activationDidCompleteWith` via `flushPending(activated:)`, so the first
/// snapshot after launch is never dropped (BUILD_SPEC §14).
public final class WatchSnapshotPublisher: @unchecked Sendable {
    public static let shared = WatchSnapshotPublisher()

    private let lock = NSLock()
    private var queue = PendingSnapshotQueue()

    public init() {}

    /// Pushes the snapshot as the latest context, or queues it until activation completes.
    public static func push(_ snapshot: WatchSnapshot) { shared.push(snapshot) }

    public func push(_ snapshot: WatchSnapshot) {
        #if canImport(WatchConnectivity)
        guard WCSession.isSupported() else { return }
        let session = WCSession.default
        let activated = session.activationState == .activated
        lock.lock()
        let toSend = queue.enqueueOrSend(snapshot, isActivated: activated)
        lock.unlock()
        if let toSend { send(toSend, via: session) }
        #endif
    }

    /// Call from `session(_:activationDidCompleteWith:error:)`. Sends the newest queued snapshot
    /// when the session became active; keeps it queued otherwise (a later activation will flush).
    public func flushPending(activated: Bool) {
        #if canImport(WatchConnectivity)
        guard activated, WCSession.isSupported() else { return }
        lock.lock()
        let toSend = queue.drain()
        lock.unlock()
        if let toSend { send(toSend, via: WCSession.default) }
        #endif
    }

    /// Whether a snapshot is waiting for activation (diagnostics / tests).
    public var hasPending: Bool {
        lock.lock(); defer { lock.unlock() }
        return queue.pending != nil
    }

    #if canImport(WatchConnectivity)
    private func send(_ snapshot: WatchSnapshot, via session: WCSession) {
        if let context = try? snapshot.asApplicationContext() {
            try? session.updateApplicationContext(context)
        }
    }
    #endif
}
