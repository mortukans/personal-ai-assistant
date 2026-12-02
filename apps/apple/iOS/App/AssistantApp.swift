import SwiftUI
import AssistantKit

/// iOS app entry point (SwiftUI `App` lifecycle). Deployment target iOS 17.0.
///
/// XCODE: This file belongs to the iOS App target. Add the AssistantKit local package as a
/// dependency of that target (see apps/apple/README.md).
@main
struct AssistantApp: App {
    @UIApplicationDelegateAdaptor(PushDelegate.self) private var pushDelegate
    @StateObject private var model = AppModel()

    var body: some Scene {
        WindowGroup {
            RootView()
                .environmentObject(model)
                .task { await model.bootstrap() }
                .onAppear { pushDelegate.model = model }
        }
    }
}
