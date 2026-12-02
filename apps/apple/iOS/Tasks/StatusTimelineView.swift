import SwiftUI
import AssistantKit

/// Vertical event timeline. Each node is one server event (monotonic sequence), with its honest
/// label and timestamp. This is the authoritative progress record — not a speculative narrative.
struct StatusTimelineView: View {
    let events: [Event]

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            ForEach(Array(events.enumerated()), id: \.element.id) { index, event in
                HStack(alignment: .top, spacing: 12) {
                    VStack(spacing: 0) {
                        Circle().fill(color(for: event.type)).frame(width: 10, height: 10)
                        if index < events.count - 1 {
                            Rectangle().fill(.secondary.opacity(0.3)).frame(width: 2)
                        }
                    }
                    .frame(minHeight: 34)

                    VStack(alignment: .leading, spacing: 2) {
                        Text(event.timelineLabel).font(.subheadline)
                        Text(event.occurredAt, format: .dateTime.hour().minute().second())
                            .font(.caption2).foregroundStyle(.secondary)
                    }
                    Spacer()
                }
                .accessibilityElement(children: .combine)
                .accessibilityLabel("\(event.timelineLabel)")
            }
        }
    }

    private func color(for type: EventType) -> Color {
        switch type {
        case .completed: return .green
        case .failed, .canceled: return .red
        case .awaitingApproval: return .orange
        default: return .blue
        }
    }
}
