import SwiftUI
import UIKit
import AssistantKit

/// "Pair another device": a paired iPhone mints a short-lived device pairing code (owner-
/// authenticated `POST /v1/auth/device/pair/start`) for the Apple Watch or a second iPhone.
/// Shown large with an expiry countdown and a Copy button (BUILD_SPEC §10).
struct DevicePairingCodeView: View {
    @EnvironmentObject private var model: AppModel
    @Environment(\.dismiss) private var dismiss
    @State private var response: PairStartResponse?
    @State private var error: String?
    @State private var busy = false

    var body: some View {
        NavigationStack {
            PairingCodeContent(
                headline: "Enter this code on the other device",
                code: response?.pairingCode,
                expiresAt: response?.expiresAt,
                copyPayload: response?.pairingCode,
                copyLabel: "Copy code",
                instructions: "On the Apple Watch (or another iPhone) set the same backend URL — \(model.config.baseURL.absoluteString) — then type this code. Codes are single-use, case-insensitive and expire; mint a new one if it runs out.",
                error: error,
                busy: busy,
                onMint: { await mint() })
            .navigationTitle("Pair another device")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .topBarTrailing) { Button("Done") { dismiss() } } }
        }
        .task { await mint() }
    }

    private func mint() async {
        busy = true; defer { busy = false }
        error = nil
        do { response = try await model.session.api.startDevicePairing() }
        catch let e as APIError { error = e.userMessage }
        catch let err { error = err.localizedDescription }
    }
}

/// "Pair a PC": mints a worker pairing challenge (`POST /v1/workers/pair/start`) and shows the
/// exact command to run on the PC: `python -m worker.pair <challenge>`.
struct WorkerPairingChallengeView: View {
    @EnvironmentObject private var model: AppModel
    @Environment(\.dismiss) private var dismiss
    @State private var response: WorkerPairStartResponse?
    @State private var error: String?
    @State private var busy = false

    private var command: String? {
        response.map { "python -m worker.pair \($0.pairingChallenge)" }
    }

    var body: some View {
        NavigationStack {
            PairingCodeContent(
                headline: "Run this on the PC (in services/pc-worker)",
                code: command,
                expiresAt: response?.expiresAt,
                copyPayload: command,
                copyLabel: "Copy command",
                instructions: "The worker must be configured with the same backend URL (\(model.config.baseURL.absoluteString)). After pairing, start the worker; it appears under Workers once it heartbeats.",
                error: error,
                busy: busy,
                onMint: { await mint() })
            .navigationTitle("Pair a PC")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .topBarTrailing) { Button("Done") { dismiss() } } }
        }
        .task { await mint() }
    }

    private func mint() async {
        busy = true; defer { busy = false }
        error = nil
        do { response = try await model.session.api.startWorkerPairing() }
        catch let e as APIError { error = e.userMessage }
        catch let err { error = err.localizedDescription }
    }
}

/// Shared presentation: big monospaced code, live "expires in" countdown, Copy, and re-mint.
private struct PairingCodeContent: View {
    let headline: String
    let code: String?
    let expiresAt: Date?
    let copyPayload: String?
    let copyLabel: String
    let instructions: String
    let error: String?
    let busy: Bool
    let onMint: () async -> Void

    @State private var now = Date()
    @State private var copied = false
    private let ticker = Timer.publish(every: 1, on: .main, in: .common).autoconnect()

    private var remaining: TimeInterval? { expiresAt.map { max(0, $0.timeIntervalSince(now)) } }
    private var expired: Bool { (remaining ?? 1) <= 0 }

    var body: some View {
        VStack(spacing: 18) {
            Text(headline).font(.headline).multilineTextAlignment(.center)

            if busy && code == nil {
                ProgressView("Requesting…")
            } else if let code {
                Text(code)
                    .font(.system(.title2, design: .monospaced).weight(.semibold))
                    .multilineTextAlignment(.center)
                    .textSelection(.enabled)
                    .padding()
                    .frame(maxWidth: .infinity)
                    .background(Color(.secondarySystemBackground), in: RoundedRectangle(cornerRadius: 14))
                    .accessibilityLabel("Pairing code \(code)")

                if let remaining {
                    Text(expired ? "Expired — mint a new one" : "Expires in \(Self.format(remaining))")
                        .font(.caption.monospacedDigit())
                        .foregroundStyle(expired ? Color.red : Color.secondary)
                }

                HStack {
                    Button {
                        if let copyPayload { UIPasteboard.general.string = copyPayload; copied = true }
                    } label: {
                        Label(copied ? "Copied" : copyLabel, systemImage: copied ? "checkmark" : "doc.on.doc")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.bordered)
                    .disabled(copyPayload == nil || expired)

                    Button {
                        copied = false
                        Task { await onMint() }
                    } label: {
                        Label("New code", systemImage: "arrow.clockwise").frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(busy)
                }
            }

            if let error {
                Text(error).font(.caption).foregroundStyle(.red).multilineTextAlignment(.center)
                Button("Try again") { Task { await onMint() } }.disabled(busy)
            }

            Text(instructions)
                .font(.caption).foregroundStyle(.secondary).multilineTextAlignment(.center)

            Spacer()
        }
        .padding()
        .onReceive(ticker) { now = $0 }
    }

    private static func format(_ seconds: TimeInterval) -> String {
        let s = Int(seconds.rounded(.down))
        return String(format: "%d:%02d", s / 60, s % 60)
    }
}
