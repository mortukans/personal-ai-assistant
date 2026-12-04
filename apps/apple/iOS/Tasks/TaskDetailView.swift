import SwiftUI
import AssistantKit

/// Task detail: execution context, status timeline/events, verified result, diff summary, approvals,
/// and stop/retry. Streams live events while open; reconstructs truthful state on appear.
struct TaskDetailView: View {
    @EnvironmentObject private var model: AppModel
    let taskId: String
    @State private var showDiff = false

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
            }

            if let result = model.taskStore.verifiedOutcome(for: taskId) {
                Section("Verified result") { ResultSummary(result: result) { showDiff = true } }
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
                    Button(role: .destructive) { Task { await model.taskStore.cancel(taskId) } } label: {
                        Label("Stop", systemImage: "stop.circle")
                    }
                }
                if let task, task.state.lifecycle == .failed {
                    Button { Task { await retry(task) } } label: { Label("Retry", systemImage: "arrow.clockwise") }
                }
            }
        }
        .sheet(isPresented: $showDiff) {
            if let result = model.taskStore.verifiedOutcome(for: taskId) {
                DiffReviewView(result: result)
            }
        }
        .task {
            await model.taskStore.loadDetail(taskId)
            model.taskStore.startStreaming(taskId, sse: model.session.sse)
        }
        .onDisappear { model.taskStore.stopStreaming(taskId) }
        .refreshable { await model.taskStore.loadDetail(taskId) }
    }

    private var workerName: String? { model.workers.first { $0.id == task?.workerId }?.name }
    private var projectName: String? { model.projects.first { $0.id == task?.projectId }?.displayName }

    private func capabilitiesRow(_ caps: [Capability]) -> some View {
        ViewThatFits(in: .horizontal) {
            HStack { capChips(caps) }
            VStack(alignment: .leading) { capChips(caps) }
        }
    }
    @ViewBuilder private func capChips(_ caps: [Capability]) -> some View {
        ForEach(caps, id: \.self) { c in RiskBadge(risk: c.riskClass) }
    }

    private func decide(_ approval: Approval, _ decision: ApprovalDecision) async {
        _ = try? await model.session.api.decideApproval(approval.id, decision: decision, nonce: approval.nonce)
        await model.taskStore.loadDetail(taskId)   // always re-fetch; never assume success
        await model.refreshApprovals()             // keep Home's pending list truthful too
    }

    private func retry(_ task: AssistantTask) async {
        // A retry is a NEW task with a fresh idempotency key — never a silent re-run of a side effect.
        let create = TaskCreate(taskType: task.taskType, instruction: task.instruction,
                                requestedCapabilities: task.requestedCapabilities)
        _ = await model.taskStore.submit(create)
    }
}

private struct ResultSummary: View {
    let result: CodingResult
    let onReviewDiff: () -> Void
    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            if let s = result.summary { Text(s) }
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

            if result.diffArtifactRef != nil {
                Button { onReviewDiff() } label: { Label("Review diff", systemImage: "doc.on.doc") }
                    .buttonStyle(.bordered)
            }
        }
    }
}
