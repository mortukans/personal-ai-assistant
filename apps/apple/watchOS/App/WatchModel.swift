import SwiftUI
import AssistantKit

/// Root state for the independent watch app. Authenticates + fetches directly from the backend.
///
/// The backend URL is set on the watch itself (pairing screen) and can be adopted from the phone's
/// snapshot ONLY while the watch has no URL of its own; `setBackendURL` rebuilds the session so the
/// change applies without a relaunch (BUILD_SPEC §10).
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

    @Published private(set) var config: AppConfig
    @Published private(set) var session: AssistantSession
    private let tokenStore: KeychainTokenStore
    let connectivity = WatchConnectivityManager()
    private var periodicRefresh: Task<Void, Never>?

    private static let refreshInterval: Duration = .seconds(10)

    /// Push-to-talk view-model, bound to the live API (created lazily so it uses the real session).
    /// Reassigned by `setBackendURL`; the root view re-renders because `session` is published.
    lazy var mic: WatchMicViewModel = WatchMicViewModel(api: session.api, voiceEnabled: true)

    init() {
        // The watch stores its OWN device-session tokens (independent app signs in on the watch).
        let store = KeychainTokenStore(service: "lv.assistant.watch.tokens", account: "watch-session")
        let resolved = AppConfig.resolve()
        self.tokenStore = store
        self.config = resolved
        self.session = AssistantSession(config: resolved, tokenStore: store)
        connectivity.onSnapshot = { [weak self] snap in
            Task { @MainActor in await self?.receiveSnapshot(snap) }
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

    // MARK: - Backend URL

    /// Persist the URL and rebuild the session + mic view-model so the change applies now.
    func setBackendURL(_ url: URL) async {
        AppConfig.saveBackendURLOverride(url)
        guard url != config.baseURL else { return }
        let newConfig = AppConfig(baseURL: url, voiceEnabled: config.voiceEnabled)
        config = newConfig
        let newSession = AssistantSession(config: newConfig, tokenStore: tokenStore)
        session = newSession
        mic = WatchMicViewModel(api: newSession.api, voiceEnabled: true)
        recentTasks = []; pendingApprovals = []; banner = nil
        if authState == .paired { await refresh() }
    }

    /// Snapshot from the phone. Adopt its backend URL only when this watch has no URL of its own
    /// yet (first run convenience); afterwards the watch's own setting always wins (independence).
    private func receiveSnapshot(_ snap: WatchSnapshot) async {
        snapshot = snap
        guard !AppConfig.hasBackendURLOverride(),
              let raw = snap.backendURL,
              let url = try? AppConfig.validatedBackendURL(raw) else { return }
        await setBackendURL(url)
    }

    // MARK: - Refresh

    func refresh() async {
        let api = session.api
        do {
            async let tasks = api.tasks()
            async let approvals = api.pendingApprovals()
            let fetched = try await tasks
            self.recentTasks = Array(fetched.sorted { $0.updatedAt > $1.updatedAt }.prefix(10))
            // One list call instead of a detail fetch per awaiting task. If the list call fails,
            // keep what we had (minus anything that expired meanwhile) rather than inventing state.
            if let list = try? await approvals {
                self.pendingApprovals = list.filter { $0.isActionable() }
            } else {
                self.pendingApprovals = self.pendingApprovals.filter { $0.isActionable() }
            }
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

    /// Foreground polling (BUILD_SPEC §10: clients refresh while visible). Called from the scene
    /// phase: one loop at a time — starting cancels any previous loop, so it can never double-fire.
    func setActive(_ active: Bool) {
        periodicRefresh?.cancel()
        periodicRefresh = nil
        guard active else { return }
        if authState == .paired { Task { await refresh() } }   // foreground: refresh now
        periodicRefresh = Task { [weak self] in
            while !Task.isCancelled {
                do { try await Task.sleep(for: WatchModel.refreshInterval) } catch { return }
                guard let self else { return }
                if self.authState == .paired { await self.refresh() }
            }
        }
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
