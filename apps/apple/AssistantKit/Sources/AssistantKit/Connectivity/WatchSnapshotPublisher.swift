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
public enum WatchSnapshotPublisher {
    /// Activates a default session (idempotent) and pushes the snapshot as the latest context.
    public static func push(_ snapshot: WatchSnapshot) {
        #if canImport(WatchConnectivity)
        guard WCSession.isSupported() else { return }
        let session = WCSession.default
        guard session.activationState == .activated else { return }
        if let context = try? snapshot.asApplicationContext() {
            try? session.updateApplicationContext(context)
        }
        #endif
    }
}
