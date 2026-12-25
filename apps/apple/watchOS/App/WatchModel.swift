import SwiftUI
import WatchKit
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
    /// Honest APNs registration state (BUILD_SPEC §14 PUSH-01, best effort on watchOS).
    @Published private(set) var pushStatus: PushRegistrationStatus = .waitingForToken
    private var apnsTokenHex: String?
    private let tokenStore: KeychainTokenStore
    /// The watch's own device identity keypair (Keychain, this device only; BUILD_SPEC §14).
    private let deviceKeyStore = KeychainDeviceKeyStore()
    let connectivity = WatchConnectivityManager()
    private var periodicRefresh: Task<Void, Never>?
    /// Approval ids already shown to the user; a background refresh plays the approval haptic only
    /// for ids not in this set (BUILD_SPEC §13 watch background refresh).
    private var seenApprovalIds: Set<String> = []

    private static let refreshInterval: Duration = .seconds(10)
    /// Preferred lead time for the next `WKApplicationRefreshBackgroundTask` (~15 min, §13).
    private static let backgroundRefreshLead: TimeInterval = 15 * 60

    /// Push-to-talk view-model, bound to the live API (created lazily so it uses the real session).
    /// Reassigned by `setBackendURL`; the root view re-renders because `session` is published.
    lazy var mic: WatchMicViewModel = makeMic(api: session.api)

    private func makeMic(api: APIClient) -> WatchMicViewModel {
        // A task created from a watch proposal is tracked in the Tasks list right away (§13).
        WatchMicViewModel(api: api, voiceEnabled: true,
                          onTaskCreated: { [weak self] in await self?.refresh() })
    }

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
        await observeSessionEnd()
        if await session.isPaired() {
            authState = .paired
            await refresh()
            registerForRemoteNotificationsIfPaired()
        } else {
            // Seed from the opportunistic snapshot if present, but we still need to pair to act.
            authState = .unpaired
        }
    }

    /// Revoked or expired session: show the pairing screen again. The watch has no sign-out button,
    /// so without this it stayed on "Your session expired" with no way to pair.
    private func observeSessionEnd() async {
        let observed = ObjectIdentifier(session)   // not the session itself: its token provider keeps this closure
        await session.tokens.setSessionEndedHandler { [weak self] in
            Task { @MainActor in
                guard let self, ObjectIdentifier(self.session) == observed else { return }
                self.recentTasks = []; self.pendingApprovals = []; self.seenApprovalIds = []
                self.banner = nil
                self.mic = self.makeMic(api: self.session.api)
                self.authState = .unpaired
            }
        }
    }

    // MARK: - Device identity (BUILD_SPEC §14)

    /// Base64 of the 65-byte X9.63 P-256 public key this watch pairs with. Created on first use;
    /// the private key never leaves the watch's Keychain.
    func devicePublicKeyBase64() throws -> String {
        try DeviceKey.loadOrCreate(store: deviceKeyStore).publicKeyBase64
    }

    /// Called by the pairing screen after `completePairing` succeeded.
    func didPair() async {
        authState = .paired
        await refresh()
        registerForRemoteNotificationsIfPaired()
    }

    // MARK: - Push token (PUSH-01, best effort: watchOS budgets background pushes)

    /// Same rule as the iPhone: Debug builds carry the `development` aps-environment (sandbox),
    /// Release/TestFlight builds `production`. See `AppModel.pushEnvironment` for the nuance.
    static let pushEnvironment: PushEnvironment = {
        #if DEBUG
        return .sandbox
        #else
        return .production
        #endif
    }()

    /// Asks APNs for a token; the answer lands in `WatchDelegate` → `receivedPushToken` /
    /// `pushRegistrationFailed`. Without the Push Notifications capability on the watch target
    /// (not yet in project.yml) this fails fast and `pushStatus` says so.
    func registerForRemoteNotificationsIfPaired() {
        guard authState == .paired else { return }
        WKApplication.shared().registerForRemoteNotifications()
    }

    func receivedPushToken(_ hex: String) async {
        apnsTokenHex = hex
        if authState == .paired {
            await registerPushTokenIfPossible()
        } else {
            pushStatus = .tokenHeld
        }
    }

    func pushRegistrationFailed(_ message: String) {
        apnsTokenHex = nil
        pushStatus = .failed(message)
    }

    private func registerPushTokenIfPossible() async {
        guard authState == .paired, let hex = apnsTokenHex else { return }
        guard let deviceId = await session.tokens.deviceId() else { return }
        let api = session.api
        let env = WatchModel.pushEnvironment
        do {
            try await api.registerPushToken(deviceId: deviceId, token: hex, platform: .watchos, environment: env)
            pushStatus = .registered(env)
        } catch let e as APIError {
            pushStatus = .failed(e.userMessage)
        } catch let err {
            pushStatus = .failed(err.localizedDescription)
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
        await observeSessionEnd()
        mic = makeMic(api: newSession.api)
        recentTasks = []; pendingApprovals = []; banner = nil; seenApprovalIds = []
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
            // Foreground refreshes show the approvals on screen, so they count as seen.
            self.seenApprovalIds.formUnion(self.pendingApprovals.map(\.id))
            self.isOnline = true
            self.banner = nil
        } catch APIError.cancelled {
            // Swiping to another page cancels this request; keep what is on screen.
        } catch is CancellationError {
        } catch APIError.offline {
            self.isOnline = false
            self.banner = "Offline — showing last known state."
        } catch {
            self.banner = (error as? APIError)?.userMessage ?? "Couldn't refresh."
        }
    }

    /// Background refresh entry (`WKApplicationRefreshBackgroundTask` via `WatchDelegate`, or a
    /// silent push). Always re-fetches authoritative state (tasks + pending approvals), plays the
    /// approval haptic when an approval id not seen before appears, and schedules the next refresh.
    func backgroundRefresh() async {
        defer { scheduleBackgroundRefresh() }
        guard authState == .paired else { return }
        let known = seenApprovalIds
        await refresh()                       // marks the fetched ids as seen
        let fresh = pendingApprovals.filter { !known.contains($0.id) }
        if !fresh.isEmpty { Haptics.play(.approvalNeeded) }
    }

    /// Ask watchOS for a background refresh ~15 min out (BUILD_SPEC §13). Called when the scene
    /// goes inactive/background and again after each background refresh. The system treats the
    /// date as a preference and budgets refreshes; a scheduling error is non-fatal.
    func scheduleBackgroundRefresh() {
        let preferred = Date().addingTimeInterval(WatchModel.backgroundRefreshLead)
        WKApplication.shared().scheduleBackgroundRefresh(withPreferredDate: preferred, userInfo: nil) { _ in
            // Best effort: nothing to do on failure beyond trying again at the next scene change.
        }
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
