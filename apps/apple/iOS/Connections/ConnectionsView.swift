import SwiftUI
import AssistantKit

/// Connections: providers (phase-3 integration stubs), workers (heartbeat/version), devices.
struct ConnectionsView: View {
    @EnvironmentObject private var model: AppModel
    @State private var showDevicePairing = false
    @State private var showWorkerPairing = false

    var body: some View {
        NavigationStack {
            List {
                Section("Pair") {
                    Button { showDevicePairing = true } label: {
                        Label("Pair another device", systemImage: "applewatch.radiowaves.left.and.right")
                    }
                    Button { showWorkerPairing = true } label: {
                        Label("Pair a PC", systemImage: "desktopcomputer")
                    }
                    Text("This iPhone mints the short-lived codes; the other device or PC must use the same backend URL (\(model.config.baseURL.absoluteString)).")
                        .font(.caption2).foregroundStyle(.secondary)
                }

                Section("Workers") {
                    if model.workers.isEmpty { Text("No workers paired.").foregroundStyle(.secondary) }
                    ForEach(model.workers) { worker in
                        VStack(alignment: .leading, spacing: 4) {
                            HStack {
                                Text(worker.name).font(.headline)
                                Spacer()
                                Circle().fill(worker.isOnline() ? .green : .gray).frame(width: 10, height: 10)
                                Text(worker.isOnline() ? "Online" : "Offline").font(.caption).foregroundStyle(.secondary)
                            }
                            Text(worker.platform).font(.caption).foregroundStyle(.secondary)
                            Text("Heartbeat: \(Format.ago(worker.lastHeartbeat))").font(.caption2).foregroundStyle(.secondary)
                            if !worker.capabilities.isEmpty {
                                Text(worker.capabilities.joined(separator: ", "))
                                    .font(.caption2.monospaced()).foregroundStyle(.tertiary)
                            }
                        }
                    }
                }

                Section("Devices") {
                    ForEach(model.devices) { device in
                        HStack {
                            Image(systemName: device.type == .watch ? "applewatch" : "iphone")
                            VStack(alignment: .leading) {
                                Text(device.name)
                                Text("Last seen \(Format.ago(device.lastSeenAt))").font(.caption).foregroundStyle(.secondary)
                            }
                            Spacer()
                            if device.isActive {
                                Button("Revoke", role: .destructive) { Task { await revoke(device) } }
                                    .font(.caption)
                            } else {
                                Text("Revoked").font(.caption).foregroundStyle(.red)
                            }
                        }
                    }
                }

                Section("Providers") {
                    // Phase-3 OAuth stubs; connecting opens a provider flow (handled by backend).
                    ProviderRow(name: "GitHub", systemImage: "chevron.left.forwardslash.chevron.right")
                    ProviderRow(name: "Slack", systemImage: "number")
                    Text("Connecting a provider opens its sign-in in your browser. We never store provider secrets on this device.")
                        .font(.caption2).foregroundStyle(.secondary)
                }
            }
            .navigationTitle("Connections")
            .refreshable { await model.refreshAll() }
            .sheet(isPresented: $showDevicePairing, onDismiss: { Task { await model.refreshAll() } }) {
                DevicePairingCodeView().environmentObject(model)
            }
            .sheet(isPresented: $showWorkerPairing, onDismiss: { Task { await model.refreshAll() } }) {
                WorkerPairingChallengeView().environmentObject(model)
            }
        }
    }

    private func revoke(_ device: Device) async {
        try? await model.session.api.revokeDevice(device.id)
        if let d = try? await model.session.api.devices() { model.devices = d }
    }
}

private struct ProviderRow: View {
    let name: String; let systemImage: String
    var body: some View {
        HStack {
            Label(name, systemImage: systemImage)
            Spacer()
            Text("Not connected").font(.caption).foregroundStyle(.secondary)
            // VERIFY: wire to POST /v1/integrations/{provider}/connect when phase-3 lands.
            Button("Connect") { }.font(.caption).disabled(true)
        }
    }
}
