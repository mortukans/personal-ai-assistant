import Foundation
import AssistantKit
#if canImport(WatchConnectivity)
import WatchConnectivity
#endif

/// Opportunistic phone → watch channel. We use `updateApplicationContext` ("latest state only") to
/// receive the most recent task snapshot when the phone is around. This is NEVER the data source;
/// the watch fetches authoritative state over URLSession (RESEARCH_FACTS: "WCSession can't be its
/// main data source"). If the phone is away, everything still works.
final class WatchConnectivityManager: NSObject, @unchecked Sendable {
    var onSnapshot: (@Sendable (WatchSnapshot) -> Void)?

    #if canImport(WatchConnectivity)
    private var session: WCSession? { WCSession.isSupported() ? WCSession.default : nil }
    #endif

    func activate() {
        #if canImport(WatchConnectivity)
        guard let session else { return }
        session.delegate = self
        session.activate()
        // Seed from any context already delivered.
        if let snap = WatchSnapshot.from(applicationContext: session.receivedApplicationContext) {
            onSnapshot?(snap)
        }
        #endif
    }
}

#if canImport(WatchConnectivity)
extension WatchConnectivityManager: WCSessionDelegate {
    func session(_ session: WCSession, activationDidCompleteWith activationState: WCSessionActivationState, error: Error?) {}

    func session(_ session: WCSession, didReceiveApplicationContext applicationContext: [String: Any]) {
        if let snap = WatchSnapshot.from(applicationContext: applicationContext) {
            onSnapshot?(snap)
        }
    }
}
#endif
