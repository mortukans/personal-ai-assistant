import SwiftUI
import AssistantKit

/// Root state for the independent watch app. Authenticates + fetches directly from the backend.
@MainActor
final class WatchModel: ObservableObject {
    enum AuthState: Equatable { case loading, unpaired, paired }

    @Published var authState: AuthState = .loading
    @Published var recentTasks: [AssistantTask] = []
    @Published var pendingApprovals: [Approval] = []
    @Published var snapshot: WatchSnapshot?        // opportunistic WC snapshot (may be stale)
    @Published var lastResponseText: String?
    @Published var banner: String?                 // honest offline/error status
    @Published var isOnline = true

    let session: AssistantSession
    let connectivity = WatchConnectivityManager()

    /// Push-to-talk view-model, bound to the live API (created lazily so it uses the real session).
    lazy var mic: WatchMicViewModel = WatchMicViewModel(api: session.api, voiceEnabled: true)

    init() {
        // The watch stores its OWN device-session tokens (independent app signs in on the watch).
        let store = KeychainTokenStore(service: "com.example.assistant.watch.tokens", account: "watch-session")
        self.session = AssistantSession(tokenStore: store)
        connectivity.onSnapshot = { [weak self] snap in
            Task { @MainActor in self?.snapshot = snap }
        }
        connectivity.activate()
    }

    func bootstrap() async {
        if await session.isPaired() {
            authState = .paired
            await refresh()
        } else {
            // Seed from the opportunistic snapshot if present, but we still need to pair to act.
            authState = .unpaired
        }
    }

    func refresh() async {
        do {
            async let tasks = session.api.tasks()
            let fetched = try await tasks
            self.recentTasks = Array(fetched.sorted { $0.updatedAt > $1.updatedAt }.prefix(10))
            // Derive pending approvals from task details for those awaiting approval.
            var approvals: [Approval] = []
            for t in fetched where t.state == .awaitingApproval {
                if let d = try? await session.api.taskDetail(t.id), let a = d.pendingApproval, a.isActionable() {
                    approvals.append(a)
                }
            }
            self.pendingApprovals = approvals
            self.isOnline = true
            self.banner = nil
        } catch APIError.offline {
            self.isOnline = false
            self.banner = "Offline — showing last known state."
        } catch {
            self.banner = (error as? APIError)?.userMessage ?? "Couldn't refresh."
        }
    }

    /// Background refresh entry (silent push / scheduled). Always re-fetches authoritative state.
    func backgroundRefresh() async {
        guard authState == .paired else { return }
        await refresh()
    }

    var displayTasks: [AssistantTask] {
        if !recentTasks.isEmpty { return recentTasks }
        // Fall back to the (possibly stale) snapshot so the first screen isn't empty, clearly labeled.
        return snapshot?.recentTasks.map {
            AssistantTask(id: $0.id, taskType: .assistantQuery, state: $0.state, projectId: nil,
                          workerId: nil, instruction: $0.title, requestedCapabilities: [],
                          createdAt: $0.updatedAt, updatedAt: $0.updatedAt)
        } ?? []
    }
}
