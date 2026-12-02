import Foundation
import AssistantKit
#if canImport(WatchConnectivity)
import WatchConnectivity
#endif

/// Phone-side WatchConnectivity activator. iOS requires a delegate implementing the activation and
/// (de)activation callbacks. We use this only to push the opportunistic latest-state snapshot to the
/// watch; it is never the data path.
final class PhoneConnectivity: NSObject, @unchecked Sendable {
    static let shared = PhoneConnectivity()

    func activate() {
        #if canImport(WatchConnectivity)
        guard WCSession.isSupported() else { return }
        let session = WCSession.default
        session.delegate = self
        session.activate()
        #endif
    }

    func push(_ snapshot: WatchSnapshot) { WatchSnapshotPublisher.push(snapshot) }
}

#if canImport(WatchConnectivity)
extension PhoneConnectivity: WCSessionDelegate {
    func session(_ session: WCSession, activationDidCompleteWith activationState: WCSessionActivationState, error: Error?) {}
    func sessionDidBecomeInactive(_ session: WCSession) {}
    func sessionDidDeactivate(_ session: WCSession) { session.activate() }  // re-activate for a new watch
}
#endif
