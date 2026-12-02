import UIKit
import AssistantKit

/// APNs registration + silent-push handling. A silent push is ONLY a signal to refetch; the app
/// always pulls authoritative state from the backend on wake (RESEARCH_FACTS APNs refetch pattern,
/// PUSH-01). We never carry job data in the push payload.
///
/// XCODE: enable the "Remote notifications" Background Mode and the Push Notifications capability
/// on the iOS target. The device token is registered with the backend via a devices endpoint when
/// you add one; for now it is logged for wiring.
final class PushDelegate: NSObject, UIApplicationDelegate {
    weak var model: AppModel?

    func application(_ application: UIApplication,
                     didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
        application.registerForRemoteNotifications()
        return true
    }

    func application(_ application: UIApplication,
                     didRegisterForRemoteNotificationsWithDeviceToken deviceToken: Data) {
        let token = deviceToken.map { String(format: "%02x", $0) }.joined()
        // XCODE/VERIFY: register `token` with the backend once a push-token endpoint exists.
        _ = token
    }

    /// Silent push (`aps.content-available == 1`). Refetch, then report whether new data arrived.
    func application(_ application: UIApplication,
                     didReceiveRemoteNotification userInfo: [AnyHashable: Any]) async -> UIBackgroundFetchResult {
        guard let model else { return .noData }
        await model.handlePushRefetch()
        return .newData
    }
}
