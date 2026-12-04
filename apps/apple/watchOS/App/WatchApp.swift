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
                .onChange(of: scenePhase, initial: true) { _, phase in
                    model.setActive(phase == .active)
                }
        }
        // watchOS background refetch on a silent push / scheduled refresh. We always re-fetch
        // authoritative state from the backend; the WCSession snapshot is never the source of truth.
        .backgroundTask(.appRefresh("refresh")) {
            await model.backgroundRefresh()
        }
    }
}
