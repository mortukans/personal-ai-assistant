import SwiftUI
import Combine
import AssistantKit

/// Root app state for the iOS app. Owns the session (config + tokens + client) and the stores the
/// six sections bind to. `@MainActor` so SwiftUI binds directly.
///
/// The backend URL can change at runtime (Onboarding / Settings): `setBackendURL` rebuilds the
/// session and everything derived from it (`taskStore`, `chat`) and publishes the change, so no
/// relaunch is needed (BUILD_SPEC §10).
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

    /// Pending, unexpired approvals across all tasks (from `GET /v1/approvals?status=pending`),
    /// so Home shows them without opening a task. Falls back to the cached-detail merge when the
    /// list call fails.
    @Published private(set) var pendingApprovals: [Approval] = []

    // Feature flags / privacy toggles (persisted locally; privacy copy in Settings).
    @Published var voiceEnabled: Bool = UserDefaults.standard.object(forKey: "voiceEnabled") as? Bool ?? true {
        didSet { UserDefaults.standard.set(voiceEnabled, forKey: "voiceEnabled") }
    }

    /// Honest APNs registration state (PUSH-01). The token is registered with the backend once the
    /// device is paired and again right after pairing; failures are shown, never hidden.
    @Published private(set) var pushStatus: PushRegistrationStatus = .waitingForToken
    private var apnsTokenHex: String?

    /// Which APNs environment this build's token belongs to. Xcode Debug builds carry the
    /// `development` aps-environment (sandbox host); Release builds — TestFlight included — carry
    /// `production`. TestFlight nuance: it is NOT the sandbox; a TestFlight build must be sent via
    /// the production APNs host, which is exactly what `#if DEBUG → sandbox, else production` yields.
    static let pushEnvironment: PushEnvironment = {
        #if DEBUG
        return .sandbox
        #else
        return .production
        #endif
    }()

    /// Rebuilt when the backend URL changes; views always read these through the model.
    @Published private(set) var session: AssistantSession
    @Published private(set) var taskStore: TaskStore

    private let tokenStore: KeychainTokenStore
    /// The device identity keypair lives here (Keychain, this device only; BUILD_SPEC §14).
    private let deviceKeyStore = KeychainDeviceKeyStore()
    private var taskStoreCancellable: AnyCancellable?

    /// The Assistant tab's view-model, bound to the real API. Lazily created so it uses the live
    /// session (SwiftUI `@StateObject` can't read the environment from an initializer). Reassigned
    /// by `setBackendURL`; AssistantView re-renders because `session` is published.
    lazy var chat: ChatViewModel = makeChat(api: session.api)

    init() {
        let resolved = AppConfig.resolve()
        self.config = resolved
        // XCODE: pick a stable keychain service string that matches your bundle id.
        let store = KeychainTokenStore(service: "lv.assistant.ios.tokens", account: "device-session")
        self.tokenStore = store
        let session = AssistantSession(config: resolved, tokenStore: store)
        self.session = session
        self.taskStore = TaskStore(client: session.api)
        bindTaskStore()
    }

    /// Forward the nested store's changes so views bound to AppModel refresh when tasks update.
    private func bindTaskStore() {
        taskStoreCancellable = taskStore.objectWillChange
            .sink { [weak self] in self?.objectWillChange.send() }
    }

    private func makeChat(api: APIClient) -> ChatViewModel {
        // Read the toggle live (review finding 3.2): never capture the Bool once.
        ChatViewModel(api: api,
                      voiceEnabled: { [weak self] in self?.voiceEnabled ?? true },
                      workerForProject: { [weak self] projectId in
                          self?.projects.first { $0.id == projectId }?.workerId
                      },
                      // A task created from a chat proposal shows up in Tasks right away (§13).
                      onTaskCreated: { [weak self] in await self?.taskStore.refreshTasks() })
    }

    func bootstrap() async {
        PhoneConnectivity.shared.activate()   // opportunistic watch channel (never the data path)
        await observeSessionEnd()
        if await session.isPaired() {
            authState = .paired
            await refreshAll()
            await registerPushTokenIfPossible()   // token may already have arrived (launch order varies)
        } else {
            authState = .unpaired
            health = await tryFetch { try await session.api.health() }
        }
    }

    /// Revoked or expired session: back to pairing instead of screens that can only fail.
    private func observeSessionEnd() async {
        let observed = ObjectIdentifier(session)   // not the session itself: its token provider keeps this closure
        await session.tokens.setSessionEndedHandler { [weak self] in
            Task { @MainActor in
                guard let self, ObjectIdentifier(self.session) == observed else { return }
                self.clearLocalState()
            }
        }
    }

    // MARK: - Backend URL

    /// Persist the URL and rebuild the session + dependent stores so the change applies now.
    /// Safe to call before pairing (Onboarding) and after (Settings).
    func setBackendURL(_ url: URL) async {
        AppConfig.saveBackendURLOverride(url)
        guard url != config.baseURL else { return }
        let newConfig = AppConfig(baseURL: url, voiceEnabled: config.voiceEnabled)
        config = newConfig
        let newSession = AssistantSession(config: newConfig, tokenStore: tokenStore)
        session = newSession
        await observeSessionEnd()
        taskStore.stopAllStreaming()
        taskStore = TaskStore(client: newSession.api)
        bindTaskStore()
        chat = makeChat(api: newSession.api)
        // Everything cached came from the old host; show the truth for the new one.
        me = nil; health = nil; projects = []; workers = []; devices = []; pendingApprovals = []
        if authState == .paired {
            await refreshAll()
        } else {
            health = await tryFetch { try await newSession.api.health() }
        }
    }

    // MARK: - Refresh

    /// Build and push the latest snapshot to the watch (opportunistic).
    private func publishWatchSnapshot() {
        let items = taskStore.tasks.prefix(8).map {
            WatchSnapshot.Item(id: $0.id, title: $0.instruction, state: $0.state, updatedAt: $0.updatedAt)
        }
        let snapshot = WatchSnapshot(pendingApprovalCount: pendingApprovals.count,
                                     recentTasks: Array(items),
                                     workerOnline: workers.contains { $0.isOnline() },
                                     backendURL: config.baseURL.absoluteString)
        PhoneConnectivity.shared.push(snapshot)
    }

    func refreshAll() async {
        let api = session.api
        async let _tasks: Void = taskStore.refreshTasks()
        async let _projects = tryFetch { try await api.projects() }
        async let _workers = tryFetch { try await api.workers() }
        async let _devices = tryFetch { try await api.devices() }
        async let _me = tryFetch { try await api.me() }
        async let _health = tryFetch { try await api.health() }
        async let _approvals = tryFetch { try await api.pendingApprovals() }
        _ = await _tasks
        if let p = await _projects { projects = p }
        if let w = await _workers { workers = w }
        if let d = await _devices { devices = d }
        if let m = await _me { me = m }
        let h = await _health
        if h != nil || !Task.isCancelled { health = h }   // no answer = not healthy, never the old answer
        applyApprovals(await _approvals)
        publishWatchSnapshot()
    }

    /// Re-fetch only the workers (after pause / resume / remove on the Connections screen).
    func refreshWorkers() async {
        let api = session.api
        if let w = await tryFetch({ try await api.workers() }) { workers = w }
    }

    /// Re-fetch only the pending approvals (after a decision, or when Home appears).
    func refreshApprovals() async {
        let api = session.api
        applyApprovals(await tryFetch { try await api.pendingApprovals() })
    }

    private func applyApprovals(_ fetched: [Approval]?) {
        if let fetched {
            pendingApprovals = fetched.filter { $0.isActionable() }   // deny-on-expiry client-side too
        } else {
            // Fallback (older backend / transient error): merge from task details already cached.
            pendingApprovals = taskStore.detailByID.values
                .compactMap { $0.pendingApproval }
                .filter { $0.isActionable() }
        }
    }

    // MARK: - Device identity (BUILD_SPEC §14)

    /// Base64 of the 65-byte X9.63 P-256 public key this iPhone pairs with. The private key is
    /// created on first use and never leaves the Keychain.
    func devicePublicKeyBase64() throws -> String {
        try DeviceKey.loadOrCreate(store: deviceKeyStore).publicKeyBase64
    }

    /// First 16 hex of SHA-256 over the public key — matches `Device.publicKeyFingerprint` from
    /// the backend, so Settings can show both side by side. Nil only if the Keychain is unusable.
    var deviceKeyFingerprint: String? {
        (try? DeviceKey.loadOrCreate(store: deviceKeyStore))?.fingerprint
    }

    /// Called after a successful pairing (OnboardingView). Persisting is handled by the session.
    func didPair() async {
        authState = .paired
        await refreshAll()
        await registerPushTokenIfPossible()   // §14: register again right after pairing
    }

    func signOut() async {
        await unregisterPushTokenBestEffort()
        try? await session.signOut()
        clearLocalState()
    }

    /// `DELETE /v1/me` (BUILD_SPEC §14): the backend revokes every session and token and deletes
    /// the owner's rows and blobs; on success the app signs out locally (tokens cleared).
    /// Throws when the server refused, so the UI can say that nothing was deleted.
    func deleteAllMyData() async throws {
        try await session.api.deleteMe()
        try? await session.signOut()   // the server already killed the tokens; drop our copy
        clearLocalState()
    }

    private func clearLocalState() {
        // Fresh stores: the old ones hold this session's tasks and conversation id, which must not
        // survive into the next pairing (after "Delete all my data" that conversation is gone).
        taskStore.stopAllStreaming()
        taskStore = TaskStore(client: session.api)
        bindTaskStore()
        chat = makeChat(api: session.api)
        me = nil; projects = []; workers = []; devices = []; pendingApprovals = []
        if case .registered = pushStatus { pushStatus = .tokenHeld }
        authState = .unpaired
    }

    // MARK: - Push token (PUSH-01)

    /// From `PushDelegate` when APNs hands us a token. Registered now if paired, else held.
    func receivedPushToken(_ hex: String) async {
        apnsTokenHex = hex
        if authState == .paired {
            await registerPushTokenIfPossible()
        } else {
            pushStatus = .tokenHeld
        }
    }

    /// From `PushDelegate` when APNs registration fails (e.g. no `aps-environment` entitlement).
    func pushRegistrationFailed(_ message: String) {
        apnsTokenHex = nil
        pushStatus = .failed(message)
    }

    private func registerPushTokenIfPossible() async {
        guard authState == .paired, let hex = apnsTokenHex else { return }
        guard let deviceId = await session.tokens.deviceId() else { return }
        let api = session.api
        let env = AppModel.pushEnvironment
        do {
            try await api.registerPushToken(deviceId: deviceId, token: hex, platform: .ios, environment: env)
            pushStatus = .registered(env)
        } catch let e as APIError {
            pushStatus = .failed(e.userMessage)
        } catch let err {
            pushStatus = .failed(err.localizedDescription)
        }
    }

    private func unregisterPushTokenBestEffort() async {
        guard case .registered = pushStatus, let deviceId = await session.tokens.deviceId() else { return }
        try? await session.api.unregisterPushToken(deviceId: deviceId)
    }

    /// Silent-push / foreground refetch pattern (PUSH-01): a push is only a SIGNAL — always refetch
    /// authoritative state from the server. Never treat push payload as the data.
    func handlePushRefetch() async {
        guard authState == .paired else { return }
        await refreshAll()
    }

    /// The app became active again. Before bootstrap finished there is nothing to refresh yet.
    func refreshAfterReopening() async {
        guard authState == .paired else { return }
        await refreshAll()
    }

    private func tryFetch<T>(_ op: () async throws -> T) async -> T? {
        do { return try await op() } catch { return nil }
    }
}
