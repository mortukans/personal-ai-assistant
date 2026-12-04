import SwiftUI
import AssistantKit

/// Projects: cards; allowlisted paths shown READ-ONLY (the mobile client never supplies a path);
/// worker association. The `path_key` is a logical key the worker maps locally (BUILD_SPEC §7).
struct ProjectsView: View {
    @EnvironmentObject private var model: AppModel
    @State private var showAddProject = false

    var body: some View {
        NavigationStack {
            List {
                ForEach(model.projects) { project in
                    VStack(alignment: .leading, spacing: 6) {
                        Text(project.displayName).font(.headline)
                        HStack {
                            Image(systemName: "desktopcomputer")
                            Text(workerName(project.workerId)).font(.caption)
                        }
                        .foregroundStyle(.secondary)
                        HStack {
                            Image(systemName: "key")
                            Text("path key: \(project.pathKey)").font(.caption.monospaced())
                        }
                        .foregroundStyle(.secondary)
                        Text("The actual filesystem path stays on the worker and is never sent to this device.")
                            .font(.caption2).foregroundStyle(.tertiary)
                    }
                    .padding(.vertical, 4)
                }
            }
            .overlay {
                if model.projects.isEmpty {
                    ContentUnavailableView("No projects", systemImage: "folder",
                                           description: Text("Tap + to register a project on a paired PC."))
                }
            }
            .navigationTitle("Projects")
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button { showAddProject = true } label: { Label("Add project", systemImage: "plus") }
                }
            }
            .sheet(isPresented: $showAddProject, onDismiss: { Task { await reload() } }) {
                AddProjectView { created in
                    // Show it immediately; the authoritative list is re-fetched on dismiss.
                    if !model.projects.contains(where: { $0.id == created.id }) { model.projects.append(created) }
                }
                .environmentObject(model)
            }
            .refreshable { await reload() }
            .task { await reload() }
        }
    }

    private func reload() async {
        if let p = try? await model.session.api.projects() { model.projects = p }
        if let w = try? await model.session.api.workers() { model.workers = w }
    }

    private func workerName(_ id: String) -> String {
        model.workers.first { $0.id == id }?.name ?? id
    }
}
