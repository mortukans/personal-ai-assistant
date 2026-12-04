import WatchKit
import AssistantKit

/// Handles watch background refresh tasks. On watchOS there is no BGTaskScheduler; long-running
/// networking is via a background URLSession whose completion is delivered through
/// WKURLSessionRefreshBackgroundTask (RESEARCH_FACTS). We always re-fetch authoritative state.
///
/// This delegate is the ONE path for `WKApplicationRefreshBackgroundTask` (scheduled by
/// `WatchModel.scheduleBackgroundRefresh` when the scene leaves the foreground and again at the end
/// of each `backgroundRefresh()`); the SwiftUI `.backgroundTask(.appRefresh(_:))` modifier is
/// deliberately not used (see `WatchApp`).
///
/// It also receives the APNs token (BUILD_SPEC §14 PUSH-01): `WatchModel` calls
/// `WKApplication.shared().registerForRemoteNotifications()` once paired, the token arrives in
/// `didRegisterForRemoteNotifications(withDeviceToken:)` and is sent to
/// `PUT /v1/devices/{id}/push-token` with `platform: "watchos"`. Best effort: `watchOS/Info.plist`
/// declares no `WKBackgroundModes` and the target has no `aps-environment` entitlement yet, so on
/// current builds APNs reports a failure, which `WatchModel.pushStatus` shows honestly.
final class WatchDelegate: NSObject, WKApplicationDelegate {
    // `model` is a @MainActor type (Sendable); set from the SwiftUI layer on the main actor.
    weak var model: WatchModel?

    /// APNs token (delivered on the main thread, same isolation assertion as `handle(_:)`).
    nonisolated func didRegisterForRemoteNotifications(withDeviceToken deviceToken: Data) {
        let hex = PushToken.hex(deviceToken)
        MainActor.assumeIsolated {
            let model = self.model
            Task { @MainActor in await model?.receivedPushToken(hex) }
        }
    }

    nonisolated func didFailToRegisterForRemoteNotificationsWithError(_ error: any Error) {
        let message = error.localizedDescription
        MainActor.assumeIsolated {
            let model = self.model
            Task { @MainActor in model?.pushRegistrationFailed(message) }
        }
    }

    /// WatchKit delivers this on the main thread; we assert that isolation so the non-Sendable
    /// background-task objects stay on the main actor without an unsafe cross-actor hop.
    nonisolated func handle(_ backgroundTasks: Set<WKRefreshBackgroundTask>) {
        MainActor.assumeIsolated {
            for task in backgroundTasks {
                switch task {
                case let refresh as WKApplicationRefreshBackgroundTask:
                    let model = self.model
                    Task { @MainActor in
                        await model?.backgroundRefresh()   // also schedules the next refresh
                        refresh.setTaskCompletedWithSnapshot(false)
                    }

                case let urlTask as WKURLSessionRefreshBackgroundTask:
                    // VERIFY: re-attach to the background upload session so the system can deliver
                    // the upload's completion; the transcription response arrives via the session
                    // delegate. The simple foreground push-to-talk flow does not use this path.
                    BackgroundUpload.reattach(sessionIdentifier: urlTask.sessionIdentifier)
                    urlTask.setTaskCompletedWithSnapshot(false)

                default:
                    task.setTaskCompletedWithSnapshot(false)
                }
            }
        }
    }
}
