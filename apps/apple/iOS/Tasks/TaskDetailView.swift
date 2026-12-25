import SwiftUI
import AssistantKit

/// Task detail: execution context, status timeline/events, verified result, diff summary, approvals,
/// and stop/retry. Streams live events while open; reconstructs truthful state on appear.
struct TaskDetailView: View {
    @EnvironmentObject private var model: AppModel
    let taskId: String
    @State private var showDiff = false
    /// Honest outcome of the last Retry tap (a retry is a NEW task; we say which, or why not).
    @State private var retryMessage: String?
    /// Why Stop / Approve / Reject did not go through.
    @State private var actionError: String?

    private var detail: TaskDetail? { model.taskStore.detailByID[taskId] }
    private var task: AssistantTask? { detail?.task ?? model.taskStore.tasks.first { $0.id == taskId } }
    private var events: [Event] { model.taskStore.eventsByID[taskId] ?? [] }

    var body: some View {
        List {
            if let task {
                Section {
                    VStack(alignment: .leading, spacing: 8) {
                        HStack { StateChip(state: task.state); Spacer(); RiskBadge(risk: task.peakRisk) }
                        Text(task.instruction).font(.body)
                        ExecutionContextRow(workerName: workerName, projectName: projectName, branch: detail?.branch)
                        capabilitiesRow(task.requestedCapabilities)
                    }
                }
            }

            if let approval = model.taskStore.pendingApproval(for: taskId) {
                Section("Approval required") {
                    ApprovalCard(approval: approval,
                                 taskContext: (workerName, projectName, detail?.branch)) { decision in
                        await decide(approval, decision)
                    }
                    .listRowInsets(EdgeInsets()).listRowBackground(Color.clear)
                }
            } else if let last = detail?.lastApproval, let decision = last.decision {
                // The decided approval (BUILD_SPEC §13 `last_approval`): one small, honest line.
                // A rejection leaves the task `running`; the worker finishes without pushing.
                Section {
                    Label(decidedLine(decision, at: last.decidedAt),
                          systemImage: decision == .approved ? "checkmark.shield" : "xmark.shield")
                        .font(.caption)
                        .foregroundStyle(decision == .approved ? Color.green : Color.secondary)
                        .accessibilityValue(last.actionSummary)
                }
            }

            if let result = model.taskStore.verifiedOutcome(for: taskId) {
                Section("Verified result") {
                    ResultSummary(result: result, artifactCount: detail?.artifacts.count ?? 0) { showDiff = true }
                }
            } else if let result = detail?.result {
                // A result that is not a verified success (failed/canceled, or a status mismatch):
                // show the evidence — error, tests, diff/logs — without a green badge.
                Section("Result: \(result.status.rawValue)") {
                    ResultSummary(result: result, artifactCount: detail?.artifacts.count ?? 0) { showDiff = true }
                }
            } else if task?.state == .completed {
                // Server said completed but we don't have a verified result object yet — be honest.
                Section { Label("Finishing up — verifying result…", systemImage: "hourglass")
                    .foregroundStyle(.secondary) }
            }

            Section("Timeline") {
                if events.isEmpty {
                    Text("No events yet.").foregroundStyle(.secondary)
                } else {
                    StatusTimelineView(events: events)
                }
            }
        }
        .navigationTitle("Task")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItemGroup(placement: .topBarTrailing) {
                if let task, !task.state.isTerminal {
                    Button(role: .destructive) { Task { await stop() } } label: {
                        Label("Stop", systemImage: "stop.circle")
                    }
                }
                if let task, task.state.lifecycle == .failed {
                    Button { Task { await retry(task) } } label: { Label("Retry", systemImage: "arrow.clockwise") }
                }
            }
        }
        .sheet(isPresented: $showDiff) {
            if let detail, let result = detail.result {
                DiffReviewView(detail: detail, result: result).environmentObject(model)
            }
        }
        .alert("Retry", isPresented: Binding(get: { retryMessage != nil }, set: { if !$0 { retryMessage = nil } })) {
            Button("OK") { retryMessage = nil }
        } message: {
            Text(retryMessage ?? "")
        }
        .alert("That didn't go through", isPresented: Binding(get: { actionError != nil }, set: { if !$0 { actionError = nil } })) {
            Button("OK") { actionError = nil }
        } message: {
            Text(actionError ?? "")
        }
        .task {
            await model.taskStore.loadDetail(taskId)
            if Task.isCancelled { return }   // left already: onDisappear has run, nothing would stop the stream
            model.taskStore.startStreaming(taskId, sse: model.session.sse)
        }
        .onDisappear { model.taskStore.stopStreaming(taskId) }
        .refreshable { await model.taskStore.loadDetail(taskId) }
    }

    private var workerName: String? { model.workers.first { $0.id == task?.workerId }?.name }
    private var projectName: String? { model.projects.first { $0.id == task?.projectId }?.displayName }

    /// "Push approved at 14:03" / "Push rejected at 14:03" (time omitted if the server sent none).
    private func decidedLine(_ decision: ApprovalDecision, at date: Date?) -> String {
        let verb = decision == .approved ? "approved" : "rejected"
        guard let date else { return "Push \(verb)" }
        return "Push \(verb) at \(date.formatted(date: .omitted, time: .shortened))"
    }

    private func capabilitiesRow(_ caps: [Capability]) -> some View {
        ViewThatFits(in: .horizontal) {
            HStack { capChips(caps) }
            VStack(alignment: .leading) { capChips(caps) }
        }
    }
    @ViewBuilder private func capChips(_ caps: [Capability]) -> some View {
        // Natural width: with five capabilities the row squeezed every label into one letter per line.
        ForEach(caps, id: \.self) { c in RiskBadge(risk: c.riskClass).lineLimit(1).fixedSize() }
    }

    private func decide(_ approval: Approval, _ decision: ApprovalDecision) async {
        do {
            _ = try await model.session.api.decideApproval(approval.id, decision: decision, nonce: approval.nonce)
        } catch {
            actionError = (error as? APIError)?.userMessage ?? error.localizedDescription
        }
        await model.taskStore.loadDetail(taskId)   // always re-fetch; never assume success
        await model.refreshApprovals()             // keep Home's pending list truthful too
    }

    private func stop() async {
        await model.taskStore.cancel(taskId)
        actionError = model.taskStore.lastError?.userMessage
    }

    private func retry(_ task: AssistantTask) async {
        // A retry is a NEW task with a fresh idempotency key (`TaskCreate` mints one) — never a
        // silent re-run of a side effect. It keeps the original context: project, worker,
        // capabilities, runtime cap and review flag (BUILD_SPEC §11). The cap/review flag fall back
        // to the contract defaults when the detail doesn't carry them (see `TaskDetail`).
        let create = TaskCreate(projectId: task.projectId,
                                workerId: task.workerId,
                                taskType: task.taskType,
                                instruction: task.instruction,
                                requestedCapabilities: task.requestedCapabilities,
                                maxRuntimeSeconds: detail?.maxRuntimeSeconds ?? 1800,
                                requiresReview: detail?.requiresReview ?? true)
        let outcome = await model.taskStore.submit(create)
        switch outcome {
        case .submitted(let id):
            retryMessage = "Submitted as a new task (\(id)). Find it at the top of Tasks."
        default:
            retryMessage = outcome.userMessage
        }
    }
}

private struct ResultSummary: View {
    let result: CodingResult
    /// Number of uploaded artifacts (diff + logs) per the task detail; shown on the review button.
    let artifactCount: Int
    let onReviewDiff: () -> Void
    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            if let s = result.summary { Text(s) }
            if let err = result.error, !err.isEmpty {
                Label(err, systemImage: "exclamationmark.triangle")
                    .font(.caption).foregroundStyle(.red)
            }
            if let tests = result.testResults, !tests.isEmpty {
                ForEach(tests, id: \.commandId) { t in
                    Label("\(t.commandId): \(t.passed ?? 0) passed, \(t.failed ?? 0) failed (exit \(t.exitCode))",
                          systemImage: t.isGreen ? "checkmark.seal" : "xmark.octagon")
                        .foregroundStyle(t.isGreen ? .green : .red)
                        .font(.caption)
                }
            }
            HStack {
                Label("\(result.changedFileCount) files", systemImage: "doc.text")
                Spacer()
                // Commit/push are only true when the worker actually did them (no implied git_write).
                if result.commitCreated == true { Label("Committed", systemImage: "checkmark") }
                if result.pushed == true { Label("Pushed", systemImage: "arrow.up") }
            }
            .font(.caption).foregroundStyle(.secondary)

            // Always offered when there is a result: the review screen states plainly when no
            // diff was uploaded instead of this button silently disappearing (BUILD_SPEC §11).
            Button { onReviewDiff() } label: {
                Label(artifactCount > 0 ? "Review diff & logs (\(artifactCount))" : "Review diff & logs",
                      systemImage: "doc.on.doc")
            }
            .buttonStyle(.bordered)
        }
    }
}
