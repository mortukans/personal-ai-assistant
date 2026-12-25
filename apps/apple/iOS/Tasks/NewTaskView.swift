import SwiftUI
import AssistantKit

/// "New task" composer (BUILD_SPEC §11): instruction, project picker (the worker is the project's),
/// capability toggles, runtime cap and `requires_review` → `POST /v1/tasks` with a fresh
/// `client_request_id`. On confirmation the presenter receives the new task id and opens it.
/// Nothing is shown as "sent" unless the server acknowledged (`SubmissionOutcome.submitted`).
struct NewTaskView: View {
    @EnvironmentObject private var model: AppModel
    @Environment(\.dismiss) private var dismiss
    /// Called with the server-assigned task id once the create is confirmed, before dismissal.
    let onCreated: (String) -> Void

    @State private var instruction = ""
    @State private var projects: [Project] = []
    @State private var projectId = ""
    @State private var capabilities: Set<Capability> = [.readRepo, .editBranch, .runTests]
    @State private var runtimeMinutes = 30
    @State private var requiresReview = true
    @State private var loadingProjects = true
    @State private var busy = false
    @State private var error: String?
    /// The last body sent; an unchanged second attempt reuses its idempotency key.
    @State private var lastAttempt: TaskCreate?

    private var selectedProject: Project? { projects.first { $0.id == projectId } }
    private var selectedWorker: Worker? { model.workers.first { $0.id == selectedProject?.workerId } }
    private var canCreate: Bool {
        !busy && selectedProject != nil
            && !instruction.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    var body: some View {
        NavigationStack {
            Form {
                Section("Instruction") {
                    TextField("What should the worker do? e.g. Fix the failing date test in tests/test_example.py",
                              text: $instruction, axis: .vertical)
                        .lineLimit(3...8)
                        .accessibilityLabel("Task instruction")
                }

                Section("Project") {
                    if loadingProjects {
                        ProgressView("Loading projects…")
                    } else if projects.isEmpty {
                        ContentUnavailableView("Add a project first", systemImage: "folder.badge.plus",
                                               description: Text("Projects → + registers a path key the PC maps locally. A task always runs inside one project."))
                    } else {
                        Picker("Project", selection: $projectId) {
                            ForEach(projects) { p in Text(p.displayName).tag(p.id) }
                        }
                        HStack {
                            Image(systemName: "desktopcomputer")
                            Text(workerLine)
                            Spacer()
                            if let w = selectedWorker {
                                Circle().fill(w.isOnline() ? Color.green : Color.gray).frame(width: 10, height: 10)
                            }
                        }
                        .font(.caption).foregroundStyle(.secondary)
                    }
                }

                Section {
                    ForEach(Capability.allCases, id: \.self) { cap in
                        Toggle(isOn: binding(for: cap)) {
                            VStack(alignment: .leading, spacing: 2) {
                                HStack(spacing: 6) {
                                    Text(cap.displayName)
                                    if cap.riskClass.isSensitive {
                                        Image(systemName: "lock.fill").font(.caption2).foregroundStyle(.orange)
                                            .accessibilityLabel("needs approval")
                                    }
                                }
                                Text(cap.composerNote).font(.caption2).foregroundStyle(.secondary)
                            }
                        }
                    }
                } header: {
                    Text("Capabilities")
                } footer: {
                    Text("The backend grants capabilities by policy; sensitive ones are surfaced as approvals, never auto-granted.")
                }

                Section("Limits") {
                    Picker("Runtime cap", selection: $runtimeMinutes) {
                        Text("10 min").tag(10)
                        Text("30 min").tag(30)
                        Text("60 min").tag(60)
                    }
                    Toggle("Require my review before anything leaves the PC", isOn: $requiresReview)
                }

                if let error {
                    Section { Text(error).font(.caption).foregroundStyle(.red) }
                }
            }
            .scrollDismissesKeyboard(.immediately)   // Return adds a line here, so nothing else hides it
            .navigationTitle("New task")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() }.disabled(busy) }
                ToolbarItem(placement: .confirmationAction) {
                    Button { Task { await submit() } } label: {
                        if busy { ProgressView() } else { Text("Create") }
                    }
                    .disabled(!canCreate)
                }
            }
            .task { await loadProjects() }
        }
    }

    private var workerLine: String {
        guard let project = selectedProject else { return "Pick a project" }
        guard let w = selectedWorker else { return "Runs on worker \(project.workerId)" }
        return "Runs on \(w.name) · \(w.isOnline() ? "Online" : "Offline")"
    }

    private func binding(for cap: Capability) -> Binding<Bool> {
        Binding(
            get: { capabilities.contains(cap) },
            set: { on in if on { capabilities.insert(cap) } else { capabilities.remove(cap) } }
        )
    }

    private func loadProjects() async {
        loadingProjects = true; defer { loadingProjects = false }
        do {
            let fetched = try await model.session.api.projects()
            projects = fetched
            model.projects = fetched
            if selectedProject == nil { projectId = fetched.first?.id ?? "" }
        } catch let e as APIError {
            projects = model.projects   // whatever Home already loaded
            if projects.isEmpty { error = e.userMessage }
        } catch {
            projects = model.projects
        }
        if model.workers.isEmpty, let w = try? await model.session.api.workers() { model.workers = w }
    }

    private func submit() async {
        let text = instruction.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty, let project = selectedProject else { return }
        busy = true; defer { busy = false }
        error = nil
        // Stable, contract-ordered capability list (allCases order) from the toggle set.
        let caps = Capability.allCases.filter { capabilities.contains($0) }
        // The worker is the project's; the backend validates both belong to this user (§10).
        // `retrying` keeps the `client_request_id` when the same task is sent again after an error.
        let create = TaskCreate(projectId: project.id,
                                workerId: project.workerId,
                                taskType: .codingRequest,
                                instruction: text,
                                requestedCapabilities: caps,
                                maxRuntimeSeconds: runtimeMinutes * 60,
                                requiresReview: requiresReview).retrying(lastAttempt)
        lastAttempt = create
        let outcome = await model.taskStore.submit(create)
        switch outcome {
        case .submitted(let id):
            onCreated(id)
            dismiss()
        default:
            error = outcome.userMessage   // honest: nothing durable happened server-side
        }
    }
}
