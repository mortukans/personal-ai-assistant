import AppIntents
import SwiftUI

/// App Intent entry point: lets the user jump straight to push-to-talk from a complication, the
/// Action button, Siri, or a Shortcut. The intent only OPENS the app to the mic screen — it never
/// records or submits on its own (no background side effects; the user drives the capture).
struct StartTalkIntent: AppIntent {
    static var title: LocalizedStringResource = "Talk to Assistant"
    static var description = IntentDescription("Open the assistant and start push-to-talk.")
    static var openAppWhenRun: Bool = true

    @MainActor
    func perform() async throws -> some IntentResult {
        // Route the app to the mic screen on next launch/foreground.
        TalkRouter.shared.pendingTalk = true
        return .result()
    }
}

/// Small router the root view observes to deep-link into the mic screen.
@MainActor
final class TalkRouter: ObservableObject {
    static let shared = TalkRouter()
    @Published var pendingTalk = false
}

struct AssistantShortcuts: AppShortcutsProvider {
    static var appShortcuts: [AppShortcut] {
        AppShortcut(intent: StartTalkIntent(),
                    phrases: ["Talk to \(.applicationName)", "Ask \(.applicationName)"],
                    shortTitle: "Talk",
                    systemImageName: "mic.fill")
    }
}
