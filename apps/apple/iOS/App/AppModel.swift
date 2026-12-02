import SwiftUI
import Combine
import AssistantKit

/// Root app state for the iOS app. Owns the session (config + tokens + client) and the stores the
/// six sections bind to. `@MainActor` so SwiftUI binds directly.
@MainActor
final class AppModel: ObservableObject {
    enum AuthState: Equatable { case loading, unpaired, paired }

    @Published var authState: AuthState = .loading
    @Published var config: AppConfig
    @Published var me: Me?
    @Published var health: HealthStatus?

    @Published var projects: [Project] = []
    @Published var workers: [Worker] = []
    @Published var devices: [Device] = []

    // Feature flags / privacy toggles (persisted locally; privacy copy in Settings).
    @Published var voiceEnabled: Bool = true
    @Published var pushEnabled: Bool = true

    let session: AssistantSession
    let taskStore: TaskStore
    private var cancellables = Set<AnyCancellable>()

    /// The Assistant tab's view-model, bound to the real API. Lazily created so it uses the live
    /// session (SwiftUI `@StateObject` can't read the environment from an initializer).
    lazy var chat: ChatViewModel = ChatViewModel(api: session.api, voiceEnabled: voiceEnabled)

    init() {
        let resolved = AppConfig.resolve()
        self.config = resolved
        // XCODE: pick a stable keychain service string that matches your bundle id.
        let store = KeychainTokenStore(service: "com.example.assistant.ios.tokens", account: "device-session")
        let session = AssistantSession(config: resolved, tokenStore: store)
        self.session = session
        self.taskStore = TaskStore(client: session.api)
        // Forward the nested store's changes so views bound to AppModel refresh when tasks update.
        taskStore.objectWillChange
            .sink { [weak self] in self?.objectWillChange.send() }
            .store(in: &cancellables)
    }

    func bootstrap() async {
        PhoneConnectivity.shared.activate()   // opportunistic watch channel (never the data path)
        if await session.isPaired() {
            authState = .paired
            await refreshAll()
        } else {
            authState = .unpaired
        }
    }

    /// Build and push the latest snapshot to the watch (opportunistic).
    private func publishWatchSnapshot() {
        let items = taskStore.tasks.prefix(8).map {
            WatchSnapshot.Item(id: $0.id, title: $0.instruction, state: $0.state, updatedAt: $0.updatedAt)
        }
        let snapshot = WatchSnapshot(pendingApprovalCount: pendingApprovals.count,
                                     recentTasks: Array(items),
                                     workerOnline: workers.contains { $0.isOnline() })
        PhoneConnectivity.shared.push(snapshot)
    }

    func refreshAll() async {
        async let _tasks: Void = taskStore.refreshTasks()
        async let _projects = tryFetch { try await session.api.projects() }
        async let _workers = tryFetch { try await session.api.workers() }
        async let _devices = tryFetch { try await session.api.devices() }
        async let _me = tryFetch { try await session.api.me() }
        async let _health = tryFetch { try await session.api.health() }
        _ = await _tasks
        if let p = await _projects { projects = p }
        if let w = await _workers { workers = w }
        if let d = await _devices { devices = d }
        if let m = await _me { me = m }
        if let h = await _health { health = h }
        publishWatchSnapshot()
    }

    /// Called after a successful pairing (OnboardingView). Persisting is handled by the session.
    func didPair() async {
        authState = .paired
        await refreshAll()
    }

    func signOut() async {
        try? await session.signOut()
        me = nil; projects = []; workers = []; devices = []
        authState = .unpaired
    }

    /// Silent-push / foreground refetch pattern (PUSH-01): a push is only a SIGNAL — always refetch
    /// authoritative state from the server. Never treat push payload as the data.
    func handlePushRefetch() async {
        guard authState == .paired else { return }
        await refreshAll()
    }

    /// Pending approvals aggregated across tasks currently in detail cache.
    var pendingApprovals: [Approval] {
        taskStore.detailByID.values.compactMap { $0.pendingApproval }.filter { $0.isActionable() }
    }

    private func tryFetch<T>(_ op: () async throws -> T) async -> T? {
        do { return try await op() } catch { return nil }
    }
}
