import SwiftUI
import AssistantKit

/// Approvals sized for the watch. Shows the EXACT action + expiry countdown; deny-on-expiry. Haptic
/// on load if any are pending. Decisions re-fetch authoritative state (never assume success).
struct WatchApprovalsView: View {
    @EnvironmentObject private var model: WatchModel
    @State private var now = Date()
    private let ticker = Timer.publish(every: 1, on: .main, in: .common).autoconnect()

    var body: some View {
        ScrollView {
            VStack(spacing: 10) {
                if model.pendingApprovals.isEmpty {
                    Label("No approvals waiting", systemImage: "checkmark.circle").font(.caption).foregroundStyle(.secondary)
                }
                ForEach(model.pendingApprovals) { approval in
                    VStack(alignment: .leading, spacing: 6) {
                        HStack {
                            Image(systemName: approval.riskLevel.isSensitive ? "lock.fill" : "shield")
                            Text(approval.riskLevel.displayName).font(.caption2.weight(.semibold))
                            Spacer()
                            Text(approval.isActionable(asOf: now) ? "\(Int(approval.secondsRemaining(asOf: now)))s" : "expired")
                                .font(.caption2.monospacedDigit())
                                .foregroundStyle(approval.isActionable(asOf: now) ? Color.secondary : Color.red)
                        }
                        Text(approval.actionSummary).font(.footnote).fixedSize(horizontal: false, vertical: true)

                        HStack {
                            Button(role: .destructive) { Task { await decide(approval, .rejected) } } label: {
                                Image(systemName: "xmark")
                            }
                            Button { Task { await decide(approval, .approved) } } label: {
                                Image(systemName: "checkmark")
                            }
                            .disabled(!approval.isActionable(asOf: now))
                        }
                    }
                    .padding(8)
                    .background(.gray.opacity(0.15), in: RoundedRectangle(cornerRadius: 10))
                }
            }
            .padding(.horizontal, 6)
        }
        .navigationTitle("Approvals")
        .onReceive(ticker) { now = $0 }
        .task {
            await model.refresh()
            if !model.pendingApprovals.isEmpty { Haptics.play(.approvalNeeded) }
        }
    }

    private func decide(_ approval: Approval, _ decision: ApprovalDecision) async {
        do {
            _ = try await model.session.api.decideApproval(approval.id, decision: decision, nonce: approval.nonce)
            Haptics.play(decision == .approved ? .success : .notice)
        } catch {
            Haptics.play(.failure)   // a 409 (stale/expired/replayed) is surfaced by the refresh below
        }
        await model.refresh()         // always re-fetch; never assume success
    }
}
