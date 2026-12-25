import Foundation
import Combine

/// Authoritative, truthful client-side view of tasks. Reconstructs state from the backend
/// (snapshot + monotonic event cursor) so reopening the app shows the real state — never a stale
/// "success" (BUILD_SPEC §0 "No false success", §4 event cursor).
///
/// `@MainActor` so SwiftUI can bind directly. All mutating network work hops to the client and
/// writes results back on the main actor.
@MainActor
public final class TaskStore: ObservableObject {
    @Published public private(set) var tasks: [AssistantTask] = []
    @Published public private(set) var detailByID: [String: TaskDetail] = [:]
    @Published public private(set) var eventsByID: [String: [Event]] = [:]
    @Published public private(set) var lastError: APIError?
    @Published public private(set) var isLoading = false

    /// Local drafts not yet confirmed by the server (lifecycle = .drafted). Keyed by clientRequestId.
    @Published public private(set) var drafts: [String: TaskCreate] = [:]

    private let client: APIClient
    private var streamTasks: [String: Task<Void, Never>] = [:]

    public init(client: APIClient) { self.client = client }

    // MARK: - Lists & details

    /// Refresh the list. `tasks` is the UNFILTERED source of truth: an unfiltered fetch replaces
    /// it, a filtered fetch (`status`) only merges its rows in by id, so a filter in one screen can
    /// never clobber the list another screen shows (review finding 3.1).
    public func refreshTasks(status: TaskState? = nil) async {
        isLoading = true; defer { isLoading = false }
        do {
            let fetched = try await client.tasks(status: status)
            if status == nil {
                self.tasks = fetched.sorted { $0.updatedAt > $1.updatedAt }
            } else {
                var byID = Dictionary(tasks.map { ($0.id, $0) }, uniquingKeysWith: { _, new in new })
                for t in fetched { byID[t.id] = t }
                self.tasks = byID.values.sorted { $0.updatedAt > $1.updatedAt }
            }
            self.lastError = nil
        } catch let e as APIError {
            self.lastError = e
        } catch { self.lastError = .transport(error.localizedDescription) }
    }

    /// The list a screen should show for a state filter. Always derived from the UNFILTERED
    /// `tasks` (the server is never asked for a filtered list on the user's behalf), so switching
    /// filters is instant and never changes what other screens see (review finding 3.1).
    public func tasks(filteredBy state: TaskState?) -> [AssistantTask] {
        guard let state else { return tasks }
        return tasks.filter { $0.state == state }
    }

    public func loadDetail(_ id: String) async {
        do {
            let detail = try await client.taskDetail(id)
            self.detailByID[id] = detail
            // Reconcile the list copy with the detail's authoritative state.
            if let idx = tasks.firstIndex(where: { $0.id == id }) {
                tasks[idx] = detail.task
            }
            // Seed the event buffer up to the latest sequence the server reports.
            await loadEvents(id, after: lastSequence(for: id))
            self.lastError = nil
        } catch let e as APIError { self.lastError = e }
        catch { self.lastError = .transport(error.localizedDescription) }
    }

    /// Fetch events after our current cursor and merge, de-duplicating by `sequence`.
    public func loadEvents(_ id: String, after sequence: Int? = nil) async {
        let cursor = sequence ?? lastSequence(for: id)
        do {
            let incoming = try await client.events(taskId: id, after: cursor)
            merge(events: incoming, for: id)
        } catch let e as APIError { self.lastError = e }
        catch { self.lastError = .transport(error.localizedDescription) }
    }

    /// Our highest contiguous sequence seen for a task (the reconnect cursor, §4).
    public func lastSequence(for id: String) -> Int {
        eventsByID[id]?.map(\.sequence).max() ?? 0
    }

    /// Merge events, drop duplicates/out-of-order by sequence, keep ascending.
    public func merge(events incoming: [Event], for id: String) {
        guard !incoming.isEmpty else { return }
        var bySeq = Dictionary(uniqueKeysWithValues: (eventsByID[id] ?? []).map { ($0.sequence, $0) })
        for e in incoming { bySeq[e.sequence] = e }   // server sequence is the dedupe key
        eventsByID[id] = bySeq.values.sorted { $0.sequence < $1.sequence }
    }

    /// Whether the task is in a terminal state according to what we last fetched from the server.
    public func isTerminal(_ id: String) -> Bool {
        if let d = detailByID[id] { return d.task.state.isTerminal }
        return tasks.first { $0.id == id }?.state.isTerminal ?? false
    }

    // MARK: - Live stream (iOS). Resumes from the cursor, lossless.

    /// Follows the task until it is terminal or `stopStreaming` is called. The SSE stream is
    /// long-lived (server tails new events until terminal); whenever it ends or errors and the task
    /// is not yet terminal, we re-sync from the authoritative detail (+ events after our cursor),
    /// wait `reconnectDelay`, and reconnect from the cursor — no events lost, none duplicated
    /// (BUILD_SPEC §4/§10). Polling the detail is the fallback the server contract asks for.
    public func startStreaming(_ id: String, sse: SSEClient, reconnectDelay: Duration = .seconds(3)) {
        stopStreaming(id)
        streamTasks[id] = Task { [weak self] in
            guard let self else { return }
            while !Task.isCancelled {
                let cursor = self.lastSequence(for: id)
                do {
                    for try await event in sse.stream(taskId: id, after: cursor) {
                        if Task.isCancelled { return }
                        self.merge(events: [event], for: id)
                        if event.type.changesTaskState {
                            // State, approval card, result and branch live in the detail, not in the
                            // event: re-fetch it, because the stream stays open until the task ends.
                            await self.loadDetail(id)
                        }
                    }
                } catch {
                    // Stream dropped (network, 401, server restart): fall through to re-sync.
                }
                if Task.isCancelled || self.isTerminal(id) { return }
                await self.loadDetail(id)   // detail + events after our cursor
                if Task.isCancelled || self.isTerminal(id) { return }
                do { try await Task.sleep(for: reconnectDelay) } catch { return }
            }
        }
    }

    public func stopStreaming(_ id: String) {
        streamTasks[id]?.cancel()
        streamTasks[id] = nil
    }

    /// Ends every live stream; call before dropping the store (sign-out, other backend), otherwise
    /// its loop would keep the store alive and keep calling the old session.
    public func stopAllStreaming() {
        streamTasks.values.forEach { $0.cancel() }
        streamTasks = [:]
    }

    // MARK: - Submit (idempotent; honest about confirmation)

    /// Create a task. Returns a `SubmissionOutcome` that is truthful about what reached the server.
    /// The draft is tracked as `.drafted` until the server confirms (then removed).
    @discardableResult
    public func submit(_ create: TaskCreate, allowLocalQueue: Bool = false) async -> SubmissionOutcome {
        drafts[create.clientRequestId] = create
        do {
            let task = try await client.createTask(create)   // idempotent via client_request_id
            drafts[create.clientRequestId] = nil
            upsert(task)
            return SubmissionPolicy.outcome(forCreated: task.id)
        } catch {
            let outcome = SubmissionPolicy.outcome(for: error, clientRequestId: create.clientRequestId,
                                                   allowLocalQueue: allowLocalQueue)
            if case .queuedLocally = outcome {
                // keep the draft for retry
            } else {
                drafts[create.clientRequestId] = nil
            }
            if let e = error as? APIError { self.lastError = e }
            return outcome
        }
    }

    public func cancel(_ id: String) async {
        do { try await client.cancelTask(id); await loadDetail(id) }
        catch let e as APIError { self.lastError = e }
        catch { self.lastError = .transport(error.localizedDescription) }
    }

    private func upsert(_ task: AssistantTask) {
        if let idx = tasks.firstIndex(where: { $0.id == task.id }) { tasks[idx] = task }
        else { tasks.insert(task, at: 0) }
    }

    // MARK: - Truthful derived state

    /// The lifecycle the UI should present. Drafts (unconfirmed) are `.drafted`; everything else is
    /// derived from the server's task state. Never upgraded to `.succeeded` by a client guess.
    public func lifecycle(for id: String) -> TaskState.Lifecycle {
        if let task = tasks.first(where: { $0.id == id }) ?? detailByID[id]?.task {
            return task.state.lifecycle
        }
        return .drafted
    }

    /// A verified outcome is reported ONLY when the server says completed AND a machine-verified
    /// result is present. Otherwise we never claim success.
    public func verifiedOutcome(for id: String) -> CodingResult? {
        guard let detail = detailByID[id],
              detail.task.state == .completed,
              let result = detail.result,
              result.status == .completed else { return nil }
        return result
    }

    public func pendingApproval(for id: String) -> Approval? {
        guard let a = detailByID[id]?.pendingApproval else { return nil }
        return a.isActionable() ? a : nil   // deny-on-expiry
    }
}
