import SwiftUI
import AssistantKit

/// Tasks: list with filters. Tapping a row opens the detail (timeline/events/logs/diff/stop/retry).
/// The filter is applied locally over the store's unfiltered list, and the list refreshes every
/// ~10 s while visible and whenever the app returns to the foreground (BUILD_SPEC §10 live updates).
struct TasksView: View {
    @EnvironmentObject private var model: AppModel
    @Environment(\.scenePhase) private var scenePhase
    @State private var filter: TaskState?
    @State private var path: [String] = []
    @State private var showComposer = false
    /// Set by the composer on a confirmed create; pushed onto `path` once the sheet is gone.
    @State private var createdTaskId: String?

    private static let refreshInterval: Duration = .seconds(10)

    /// Local filter over the store's UNFILTERED list (never a server-side filtered fetch).
    private var filtered: [AssistantTask] { model.taskStore.tasks(filteredBy: filter) }

    var body: some View {
        NavigationStack(path: $path) {
            List {
                ForEach(filtered) { task in
                    NavigationLink(value: task.id) { TaskRow(task: task) }
                }
            }
            .overlay {
                if model.taskStore.tasks.isEmpty, let e = model.taskStore.lastError {
                    ContentUnavailableView("Couldn't load tasks", systemImage: "wifi.exclamationmark",
                                           description: Text(e.userMessage))
                } else if filtered.isEmpty {
                    ContentUnavailableView("No tasks", systemImage: "tray",
                                           description: Text("Tap + to send a coding task to your PC."))
                }
            }
            .navigationTitle("Tasks")
            .navigationDestination(for: String.self) { TaskDetailView(taskId: $0) }
            .sheet(isPresented: $showComposer, onDismiss: {
                if let id = createdTaskId { createdTaskId = nil; path.append(id) }
            }) {
                NewTaskView { createdTaskId = $0 }.environmentObject(model)
            }
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button { showComposer = true } label: { Label("New task", systemImage: "plus") }
                }
                ToolbarItem(placement: .topBarTrailing) {
                    Menu {
                        Button("All") { filter = nil }
                        Divider()
                        ForEach(TaskState.allCases, id: \.self) { s in
                            Button(s.displayName) { filter = s }
                        }
                    } label: {
                        Label(filter?.displayName ?? "Filter", systemImage: "line.3.horizontal.decrease.circle")
                    }
                }
            }
            // Always refresh the unfiltered source of truth; the filter is local (finding 3.1).
            .refreshable { await model.taskStore.refreshTasks() }
            // `.task` is cancelled by SwiftUI when the view disappears, so the loop never outlives it
            // and never double-fires (one loop per appearance).
            .task { await autoRefresh() }
            .onChange(of: scenePhase) { _, phase in
                if phase == .active { Task { await model.taskStore.refreshTasks() } }
            }
        }
    }

    private func autoRefresh() async {
        await model.taskStore.refreshTasks()
        while !Task.isCancelled {
            do { try await Task.sleep(for: Self.refreshInterval) } catch { return }
            if Task.isCancelled { return }
            await model.taskStore.refreshTasks()
        }
    }
}
