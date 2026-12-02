import SwiftUI
import AssistantKit

/// Recent actions / task state, sized for the small screen. Shows a staleness note when the data is
/// only the opportunistic WC snapshot (never presented as live truth).
struct WatchTasksView: View {
    @EnvironmentObject private var model: WatchModel

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 8) {
                if let banner = model.banner {
                    Label(banner, systemImage: "info.circle").font(.caption2).foregroundStyle(.secondary)
                }
                if model.recentTasks.isEmpty, let snap = model.snapshot, snap.isStale() {
                    Label("Last synced \(WatchFormat.ago(snap.generatedAt))", systemImage: "clock")
                        .font(.caption2).foregroundStyle(.orange)
                }

                ForEach(model.displayTasks) { task in
                    VStack(alignment: .leading, spacing: 3) {
                        Text(task.instruction).font(.footnote).lineLimit(2)
                        HStack {
                            Image(systemName: task.state.systemImage).foregroundStyle(task.state.tint)
                            Text(task.state.displayName).font(.caption2).foregroundStyle(.secondary)
                        }
                    }
                    .padding(.vertical, 2)
                    Divider()
                }

                if model.displayTasks.isEmpty {
                    Text("No recent tasks.").font(.caption).foregroundStyle(.secondary)
                }
            }
            .padding(.horizontal, 6)
        }
        .navigationTitle("Tasks")
        .task { await model.refresh() }
    }
}
