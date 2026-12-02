import SwiftUI
import AssistantKit

/// Tasks: list with filters. Tapping a row opens the detail (timeline/events/logs/diff/stop/retry).
struct TasksView: View {
    @EnvironmentObject private var model: AppModel
    @State private var filter: TaskState?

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
            .refreshable { await model.taskStore.refreshTasks(status: filter) }
            .task { await model.taskStore.refreshTasks() }
        }
    }
}
