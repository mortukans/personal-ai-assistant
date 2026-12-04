import SwiftUI
import AssistantKit

/// "Add project" (BUILD_SPEC §11): display name, worker picker (`GET /v1/workers`, online state
/// shown) and the logical `path_key` → `POST /v1/projects`. The phone never knows or sends a
/// filesystem path: the PC worker maps `path_key` to a local directory in its `WORKER_PROJECTS`
/// setting (BUILD_SPEC §7).
struct AddProjectView: View {
    @EnvironmentObject private var model: AppModel
    @Environment(\.dismiss) private var dismiss
    /// Called with the created project before dismissal so the list can refresh.
    let onCreated: (Project) -> Void

    @State private var displayName = ""
    @State private var workers: [Worker] = []
    @State private var workerId = ""
    @State private var pathKey = ""
    @State private var loadingWorkers = true
    @State private var busy = false
    @State private var error: String?

    private var normalizedKey: String { pathKey.trimmingCharacters(in: .whitespacesAndNewlines) }
    private var canCreate: Bool {
        !busy && !displayName.trimmingCharacters(in: .whitespaces).isEmpty
            && !workerId.isEmpty && !normalizedKey.isEmpty
    }

    var body: some View {
        NavigationStack {
            Form {
                Section("Project") {
                    TextField("Display name (e.g. Backend API)", text: $displayName)
                        .accessibilityLabel("Project display name")
                }

                Section {
                    if loadingWorkers {
                        ProgressView("Loading workers…")
                    } else if workers.isEmpty {
                        ContentUnavailableView("No PC paired", systemImage: "desktopcomputer",
                                               description: Text("Pair a PC first: Connections → Pair a PC."))
                    } else {
                        Picker("Worker", selection: $workerId) {
                            ForEach(workers) { w in
                                Text("\(w.name) · \(w.isOnline() ? "Online" : "Offline")").tag(w.id)
                            }
                        }
                    }
                } header: {
                    Text("Worker")
                } footer: {
                    Text("Tasks for this project only run on this PC.")
                }

                Section {
                    TextField("path_key (e.g. backend)", text: $pathKey)
                        .font(.body.monospaced())
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .accessibilityLabel("Path key")
                } header: {
                    Text("Path key")
                } footer: {
                    Text("A logical name, not a path. On the PC, map it to the repository directory in the worker's .env, e.g. WORKER_PROJECTS={\"\(normalizedKey.isEmpty ? "backend" : normalizedKey)\": \"C:\\\\repos\\\\backend\"} (JSON; Windows paths need doubled backslashes). The real path never leaves the PC; a task whose key the worker can't map fails instead of guessing.")
                }

                if let error {
                    Section { Text(error).font(.caption).foregroundStyle(.red) }
                }
            }
            .navigationTitle("Add project")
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
            .task { await loadWorkers() }
        }
    }

    private func loadWorkers() async {
        loadingWorkers = true; defer { loadingWorkers = false }
        do {
            let fetched = try await model.session.api.workers()
            model.workers = fetched
            workers = fetched.filter { $0.isActive }
        } catch let e as APIError {
            workers = model.workers.filter { $0.isActive }
            if workers.isEmpty { error = e.userMessage }
        } catch {
            workers = model.workers.filter { $0.isActive }
        }
        if workerId.isEmpty {
            // Prefer an online worker so the first task doesn't sit in the queue.
            workerId = (workers.first { $0.isOnline() } ?? workers.first)?.id ?? ""
        }
    }

    private func submit() async {
        guard canCreate else { return }
        busy = true; defer { busy = false }
        error = nil
        let body = ProjectCreate(displayName: displayName.trimmingCharacters(in: .whitespaces),
                                 workerId: workerId,
                                 pathKey: normalizedKey)
        do {
            let project = try await model.session.api.createProject(body)
            onCreated(project)
            dismiss()
        } catch let e as APIError {
            error = e.userMessage
        } catch let err {
            error = err.localizedDescription
        }
    }
}
