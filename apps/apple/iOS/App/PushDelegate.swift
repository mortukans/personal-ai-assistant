import UIKit
import AssistantKit

/// APNs registration + silent-push handling. A silent push is ONLY a signal to refetch; the app
/// always pulls authoritative state from the backend on wake (RESEARCH_FACTS APNs refetch pattern,
/// PUSH-01). We never carry job data in the push payload.
///
/// Registration flow (BUILD_SPEC §14): `registerForRemoteNotifications()` at launch → the token
/// arrives here → `AppModel.receivedPushToken` sends it to `PUT /v1/devices/{id}/push-token` once
/// the device is paired (and again right after pairing). A failure is surfaced in Settings.
///
/// XCODE: `iOS/Info.plist` already lists `UIBackgroundModes` = `remote-notification`, `fetch`.
/// The Push Notifications capability (`aps-environment` entitlement) is NOT yet in `project.yml` /
/// the fastlane profile, so on current builds APNs answers with
/// `didFailToRegisterForRemoteNotificationsWithError` ("no valid aps-environment entitlement") and
/// Settings shows "Not registered". Add the capability and this path lights up unchanged.
final class PushDelegate: NSObject, UIApplicationDelegate {
    weak var model: AppModel?

    func application(_ application: UIApplication,
                     didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
        application.registerForRemoteNotifications()
        return true
    }

    func application(_ application: UIApplication,
                     didRegisterForRemoteNotificationsWithDeviceToken deviceToken: Data) {
        let hex = PushToken.hex(deviceToken)
        let model = self.model
        Task { @MainActor in await model?.receivedPushToken(hex) }
    }

    func application(_ application: UIApplication,
                     didFailToRegisterForRemoteNotificationsWithError error: any Error) {
        let message = error.localizedDescription
        let model = self.model
        Task { @MainActor in model?.pushRegistrationFailed(message) }
    }

    /// Silent push (`aps.content-available == 1`). Refetch, then report whether new data arrived.
    func application(_ application: UIApplication,
                     didReceiveRemoteNotification userInfo: [AnyHashable: Any]) async -> UIBackgroundFetchResult {
        guard let model else { return .noData }
        await model.handlePushRefetch()
        return .newData
    }
}
