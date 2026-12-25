import SwiftUI
import AssistantKit

/// A small coloured capsule for a task state. VoiceOver reads the full state name.
struct StateChip: View {
    let state: TaskState
    var body: some View {
        Label(state.displayName, systemImage: state.systemImage)
            .labelStyle(.titleAndIcon)   // a List row otherwise reserves its own icon column
            .font(.caption.weight(.semibold))
            .padding(.horizontal, 8).padding(.vertical, 4)
            .background(state.tint.opacity(0.15), in: Capsule())
            .foregroundStyle(state.tint)
            .accessibilityLabel("Status: \(state.displayName)")
    }
}

/// Risk badge. High-risk classes are also marked with a lock glyph for non-colour cues (a11y).
struct RiskBadge: View {
    let risk: RiskClass
    var body: some View {
        Label(risk.displayName, systemImage: risk.isSensitive ? "lock.fill" : "shield")
            .labelStyle(.titleAndIcon)   // a List row otherwise reserves its own icon column
            .font(.caption2.weight(.semibold))
            .padding(.horizontal, 6).padding(.vertical, 3)
            .background(risk.tint.opacity(0.15), in: Capsule())
            .foregroundStyle(risk.tint)
            .accessibilityLabel("Risk: \(risk.displayName)")
    }
}

/// Shows the exact machine/project/branch/identity a task runs under (BUILD_SPEC §0 transparency).
struct ExecutionContextRow: View {
    let workerName: String?
    let projectName: String?
    let branch: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            if let workerName { line("Machine", workerName, "desktopcomputer") }
            if let projectName { line("Project", projectName, "folder") }
            if let branch { line("Branch", branch, "arrow.triangle.branch") }
        }
        .font(.caption)
        .foregroundStyle(.secondary)
    }

    private func line(_ label: String, _ value: String, _ icon: String) -> some View {
        HStack(spacing: 6) {
            Image(systemName: icon)
            Text("\(label):").fontWeight(.semibold)
            Text(value).lineLimit(1).truncationMode(.middle)
        }
        .accessibilityElement(children: .combine)
        .accessibilityLabel("\(label) \(value)")
    }
}
