import SwiftUI
import AssistantKit

/// Routes between onboarding (unpaired) and the six-section tab bar (paired).
struct RootView: View {
    @EnvironmentObject private var model: AppModel

    var body: some View {
        switch model.authState {
        case .loading:
            ProgressView("Loading…")
                .accessibilityLabel("Loading your assistant")
        case .unpaired:
            OnboardingView()
        case .paired:
            MainTabView()
        }
    }
}

/// The six navigation sections from the blueprint.
struct MainTabView: View {
    @EnvironmentObject private var model: AppModel

    var body: some View {
        TabView {
            HomeView()
                .tabItem { Label("Home", systemImage: "house") }
            AssistantView()
                .tabItem { Label("Assistant", systemImage: "bubble.left.and.text.bubble.right") }
            TasksView()
                .tabItem { Label("Tasks", systemImage: "checklist") }
            ProjectsView()
                .tabItem { Label("Projects", systemImage: "folder") }
            ConnectionsView()
                .tabItem { Label("Connections", systemImage: "antenna.radiowaves.left.and.right") }
            SettingsView()
                .tabItem { Label("Settings", systemImage: "gearshape") }
        }
    }
}
