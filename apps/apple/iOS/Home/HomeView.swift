import SwiftUI
import AssistantKit

/// Home: assistant + watch + PC health, pending approvals, recent tasks.
struct HomeView: View {
    @EnvironmentObject private var model: AppModel
    @State private var path: [String] = []
    @State private var showComposer = false
    /// Set by the composer on a confirmed create; pushed onto `path` once the sheet is gone.
    @State private var createdTaskId: String?
    @State private var decisionError: String?

    var body: some View {
        NavigationStack(path: $path) {
            List {
                Section("Health") {
                    HealthRow(title: "Assistant backend",
                              detail: model.health.map { "v\($0.version)" } ?? "Not reachable: \(model.config.baseURL.host() ?? "—")",
                              ok: model.health != nil,
                              icon: "server.rack")
                    HealthRow(title: "PC worker",
                              detail: workerSummary,
                              ok: model.health != nil && model.workers.contains { $0.isOnline() },
                              icon: "desktopcomputer")
                    HealthRow(title: "This iPhone",
                              detail: model.me?.device?.name ?? "Paired",
                              ok: model.authState == .paired,
                              icon: "iphone")
                    HealthRow(title: "Apple Watch",
                              detail: watchSummary,
                              ok: model.devices.contains { $0.type == .watch && $0.isActive },
                              icon: "applewatch")
                }

                if !model.pendingApprovals.isEmpty {
                    Section("Pending approvals") {
                        ForEach(model.pendingApprovals) { approval in
                            ApprovalCard(approval: approval,
                                         taskContext: context(for: approval.taskId)) { decision in
                                await decide(approval, decision)
                            }
                            .listRowInsets(EdgeInsets())
                            .listRowBackground(Color.clear)
                        }
                    }
                }

                Section("Recent tasks") {
                    Button { showComposer = true } label: {
                        Label("New task", systemImage: "plus.circle.fill")
                    }
                    if model.taskStore.tasks.isEmpty, let e = model.taskStore.lastError {
                        ContentUnavailableView("Couldn't load tasks", systemImage: "wifi.exclamationmark",
                                               description: Text(e.userMessage))
                    } else if model.taskStore.tasks.isEmpty {
                        ContentUnavailableView("No tasks yet", systemImage: "tray",
                                               description: Text("Send a coding task to your PC with New task."))
                    } else {
                        ForEach(model.taskStore.tasks.prefix(5)) { task in
                            NavigationLink(value: task.id) { TaskRow(task: task) }
                        }
                    }
                }
            }
            .navigationTitle("Home")
            .navigationDestination(for: String.self) { id in TaskDetailView(taskId: id) }
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button { showComposer = true } label: { Label("New task", systemImage: "plus") }
                }
            }
            .sheet(isPresented: $showComposer, onDismiss: {
                if let id = createdTaskId { createdTaskId = nil; path.append(id) }
            }) {
                NewTaskView { createdTaskId = $0 }.environmentObject(model)
            }
            .refreshable { await model.refreshAll() }
            .alert("That didn't go through", isPresented: Binding(get: { decisionError != nil }, set: { if !$0 { decisionError = nil } })) {
                Button("OK") { decisionError = nil }
            } message: {
                Text(decisionError ?? "")
            }
            // Approvals are time-boxed: re-fetch the pending list whenever Home comes on screen.
            .task { if model.authState == .paired { await model.refreshApprovals() } }
        }
    }

    private var workerSummary: String {
        guard let w = model.workers.first else { return "Not paired" }
        if model.health == nil { return "Unknown: backend not reachable" }
        return w.isOnline() ? "Online · \(w.platform)" : "Last seen \(Format.ago(w.lastHeartbeat))"
    }
    private var watchSummary: String {
        model.devices.first { $0.type == .watch }.map { "Last seen \(Format.ago($0.lastSeenAt))" } ?? "Not paired"
    }

    private func context(for taskId: String) -> (worker: String?, project: String?, branch: String?) {
        let task = model.taskStore.tasks.first { $0.id == taskId }
        let worker = model.workers.first { $0.id == task?.workerId }?.name
        let project = model.projects.first { $0.id == task?.projectId }?.displayName
        let branch = model.taskStore.detailByID[taskId]?.branch
        return (worker, project, branch)
    }

    private func decide(_ approval: Approval, _ decision: ApprovalDecision) async {
        do {
            _ = try await model.session.api.decideApproval(approval.id, decision: decision, nonce: approval.nonce)
        } catch {
            // E.g. offline, or a 409 (stale/expired/replayed); the refresh below shows the real state.
            decisionError = (error as? APIError)?.userMessage ?? error.localizedDescription
        }
        // Always re-fetch authoritative state: the task detail AND the pending list.
        await model.taskStore.loadDetail(approval.taskId)
        await model.refreshApprovals()
    }
}

private struct HealthRow: View {
    let title: String; let detail: String; let ok: Bool; let icon: String
    var body: some View {
        HStack {
            Image(systemName: icon).frame(width: 28)
            VStack(alignment: .leading) {
                Text(title)
                Text(detail).font(.caption).foregroundStyle(.secondary)
            }
            Spacer()
            Image(systemName: ok ? "checkmark.circle.fill" : "exclamationmark.triangle.fill")
                .foregroundStyle(ok ? .green : .orange)
                .accessibilityLabel(ok ? "healthy" : "attention needed")
        }
    }
}

struct TaskRow: View {
    let task: AssistantTask
    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(task.instruction).lineLimit(2)
            HStack {
                StateChip(state: task.state)
                if task.peakRisk.isSensitive { RiskBadge(risk: task.peakRisk) }
                Spacer()
                Text(Format.ago(task.updatedAt)).font(.caption2).foregroundStyle(.secondary)
            }
        }
        .padding(.vertical, 2)
    }
}
