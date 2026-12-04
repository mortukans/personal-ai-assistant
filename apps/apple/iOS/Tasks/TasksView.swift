import SwiftUI
import AssistantKit

/// Tasks: list with filters. Tapping a row opens the detail (timeline/events/logs/diff/stop/retry).
/// The filter is applied locally over the store's unfiltered list, and the list refreshes every
/// ~10 s while visible and whenever the app returns to the foreground (BUILD_SPEC §10 live updates).
struct TasksView: View {
    @EnvironmentObject private var model: AppModel
    @Environment(\.scenePhase) private var scenePhase
    @State private var filter: TaskState?

    private static let refreshInterval: Duration = .seconds(10)

    private var filtered: [AssistantTask] {
        guard let filter else { return model.taskStore.tasks }
        return model.taskStore.tasks.filter { $0.state == filter }
    }

    var body: some View {
        NavigationStack {
            List {
                ForEach(filtered) { task in
                    NavigationLink(value: task.id) { TaskRow(task: task) }
                }
            }
            .overlay { if filtered.isEmpty { ContentUnavailableView("No tasks", systemImage: "tray") } }
            .navigationTitle("Tasks")
            .navigationDestination(for: String.self) { TaskDetailView(taskId: $0) }
            .toolbar {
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
