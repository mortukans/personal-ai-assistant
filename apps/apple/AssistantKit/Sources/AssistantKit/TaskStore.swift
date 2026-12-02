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

    public func refreshTasks(status: TaskState? = nil) async {
        isLoading = true; defer { isLoading = false }
        do {
            let fetched = try await client.tasks(status: status)
            self.tasks = fetched.sorted { $0.updatedAt > $1.updatedAt }
            self.lastError = nil
        } catch let e as APIError {
            self.lastError = e
        } catch { self.lastError = .transport(error.localizedDescription) }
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

    // MARK: - Live stream (iOS). Resumes from the cursor, lossless.

    public func startStreaming(_ id: String, sse: SSEClient) {
        stopStreaming(id)
        let cursor = lastSequence(for: id)
        streamTasks[id] = Task { [weak self] in
            guard let self else { return }
            do {
                for try await event in sse.stream(taskId: id, after: cursor) {
                    if Task.isCancelled { break }
                    self.merge(events: [event], for: id)
                    if event.type == .completed || event.type == .failed || event.type == .canceled {
                        // Terminal event: refresh the authoritative detail (result/branch).
                        await self.loadDetail(id)
                    }
                }
            } catch {
                // Stream dropped: fall back to a polling catch-up from our cursor.
                await self.loadEvents(id)
            }
        }
    }

    public func stopStreaming(_ id: String) {
        streamTasks[id]?.cancel()
        streamTasks[id] = nil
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
