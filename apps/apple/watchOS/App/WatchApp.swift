import SwiftUI
import AssistantKit

/// watchOS app entry point. INDEPENDENT app (deployment target watchOS 10.0): it talks to the
/// backend directly via URLSession. WatchConnectivity is only an opportunistic channel.
///
/// XCODE: On the Watch App target → General → Deployment Info, enable
/// "Supports Running Without iOS App Installation" so the watch app is independent. If hand-editing
/// the plist, the historical key is WKRunsIndependentlyOfCompanionApp — prefer the Xcode toggle.
@main
struct WatchApp: App {
    @WKApplicationDelegateAdaptor(WatchDelegate.self) private var delegate
    @StateObject private var model = WatchModel()
    @Environment(\.scenePhase) private var scenePhase

    var body: some Scene {
        WindowGroup {
            WatchRootView()
                .environmentObject(model)
                .task { await model.bootstrap() }
                .onAppear { delegate.model = model }
                // Poll every ~10 s only while the app is active; the loop is cancelled otherwise.
                // Leaving the foreground schedules the next background refresh (~15 min, §13).
                .onChange(of: scenePhase, initial: true) { _, phase in
                    model.setActive(phase == .active)
                    if phase != .active { model.scheduleBackgroundRefresh() }
                }
        }
        // Background refresh is delivered ONLY through `WatchDelegate.handle(_:)` as a
        // `WKApplicationRefreshBackgroundTask` (the task `WKApplication.scheduleBackgroundRefresh`
        // produces has no identifier, so SwiftUI's identifier-based `.backgroundTask(.appRefresh(id))`
        // would never match it, and registering both would race for the same task). The delegate
        // path is the documented WatchKit one and also covers the URL-session completion case.
    }
}
