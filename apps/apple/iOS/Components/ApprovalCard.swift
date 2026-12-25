import SwiftUI
import AssistantKit

/// Renders a pending approval with the EXACT target + effect + expiry, and Approve/Reject actions.
/// Sensitive actions must show exactly what they will do (BUILD_SPEC §0). Deny-on-expiry: once the
/// countdown reaches zero the buttons disable themselves.
struct ApprovalCard: View {
    let approval: Approval
    let taskContext: (worker: String?, project: String?, branch: String?)
    /// Returns true on success; the caller re-fetches authoritative state afterward.
    let decide: (ApprovalDecision) async -> Void

    @State private var now = Date()
    @State private var busy = false
    private let ticker = Timer.publish(every: 1, on: .main, in: .common).autoconnect()

    private var remaining: TimeInterval { approval.secondsRemaining(asOf: now) }
    private var expired: Bool { !approval.isActionable(asOf: now) }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                RiskBadge(risk: approval.riskLevel)
                Spacer()
                Text(expired ? "Expired" : "Expires in \(Int(remaining))s")
                    .font(.caption.monospacedDigit())
                    .foregroundStyle(expired ? Color.red : Color.secondary)
            }

            Text(approval.actionSummary)
                .font(.subheadline.weight(.semibold))
                .fixedSize(horizontal: false, vertical: true)

            ExecutionContextRow(workerName: taskContext.worker,
                                projectName: taskContext.project,
                                branch: taskContext.branch)

            // Show the action hash so the user can tell nothing changed since it was displayed (APR-01).
            Text("Action fingerprint: \(approval.actionHash.prefix(12))…")
                .font(.caption2.monospaced())
                .foregroundStyle(.secondary)

            HStack {
                Button(role: .destructive) { Task { await run(.rejected) } } label: {
                    Label("Reject", systemImage: "xmark").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)

                Button { Task { await run(.approved) } } label: {
                    Label("Approve", systemImage: "checkmark").frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
                .disabled(expired || busy)
            }
        }
        .labelStyle(.titleAndIcon)   // in a List the icons would take the accent colour (blue on blue)
        .padding()
        .background(Color(.secondarySystemBackground), in: RoundedRectangle(cornerRadius: 14))
        .onReceive(ticker) { now = $0 }
        .accessibilityElement(children: .contain)
        .accessibilityHint(expired ? "This approval has expired and will be denied." : "")
    }

    private func run(_ decision: ApprovalDecision) async {
        guard !busy, !expired else { return }
        busy = true; defer { busy = false }
        await decide(decision)
    }
}
