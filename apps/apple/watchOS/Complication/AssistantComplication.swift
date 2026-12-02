import WidgetKit
import SwiftUI
import AppIntents

/// watchOS complication (WidgetKit). Shows a quick "Talk" affordance and, when known, the pending
/// approval count. Tapping launches the StartTalkIntent.
///
/// XCODE: complications live in a **Widget Extension** target (watchOS). Add one and include this
/// file + the AssistantKit package in it. The timeline here is a simple placeholder; a real build
/// would refresh it from a shared App Group container the main app writes to (WidgetKit cannot make
/// authenticated network calls on its own — never put tokens in the widget).
struct ComplicationEntry: TimelineEntry {
    let date: Date
    let pendingApprovals: Int
}

struct ComplicationProvider: TimelineProvider {
    func placeholder(in context: Context) -> ComplicationEntry { .init(date: .now, pendingApprovals: 0) }
    func getSnapshot(in context: Context, completion: @escaping (ComplicationEntry) -> Void) {
        completion(.init(date: .now, pendingApprovals: SharedState.pendingApprovals))
    }
    func getTimeline(in context: Context, completion: @escaping (Timeline<ComplicationEntry>) -> Void) {
        let entry = ComplicationEntry(date: .now, pendingApprovals: SharedState.pendingApprovals)
        completion(Timeline(entries: [entry], policy: .after(.now.addingTimeInterval(900))))
    }
}

/// Reads a small shared count the main app writes to an App Group (never credentials).
/// XCODE: configure an App Group and set the suite name below.
enum SharedState {
    static var pendingApprovals: Int {
        UserDefaults(suiteName: "group.com.example.assistant")?.integer(forKey: "pendingApprovals") ?? 0
    }
}

struct AssistantComplicationView: View {
    var entry: ComplicationEntry
    @Environment(\.widgetFamily) private var family
    var body: some View {
        switch family {
        case .accessoryCircular:
            ZStack {
                AccessoryWidgetBackground()
                if entry.pendingApprovals > 0 {
                    VStack(spacing: 0) {
                        Image(systemName: "checkmark.shield").font(.caption2)
                        Text("\(entry.pendingApprovals)").font(.caption.bold())
                    }
                } else {
                    Image(systemName: "mic.fill")
                }
            }
        default:
            Image(systemName: "mic.fill")
        }
    }
}

// XCODE: this `@main` belongs to the **Widget Extension** target ONLY. Do NOT add this file to the
// Watch App target — two `@main` entry points in one module will not compile (the Watch App's is
// WatchApp.swift).
@main
struct AssistantComplication: Widget {
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: "AssistantComplication", provider: ComplicationProvider()) { entry in
            AssistantComplicationView(entry: entry)
                .widgetURL(nil)
        }
        .configurationDisplayName("Assistant")
        .description("Quick talk and pending approvals.")
        .supportedFamilies([.accessoryCircular, .accessoryInline, .accessoryRectangular])
    }
}
