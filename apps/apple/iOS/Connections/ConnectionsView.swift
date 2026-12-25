import SwiftUI
import AssistantKit

/// Connections: providers (phase-3 integration stubs), workers (heartbeat/version, pause/resume/
/// remove — BUILD_SPEC §14 server kill switch), devices.
struct ConnectionsView: View {
    @EnvironmentObject private var model: AppModel
    @State private var showDevicePairing = false
    @State private var showWorkerPairing = false
    /// The worker whose removal is awaiting confirmation (drives the dialog).
    @State private var workerToRemove: Worker?
    @State private var workerActionError: String?
    @State private var deviceToRevoke: Device?
    @State private var busyWorkerId: String?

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

                Section {
                    if model.workers.isEmpty { Text("No workers paired.").foregroundStyle(.secondary) }
                    ForEach(model.workers) { worker in
                        WorkerRow(worker: worker, busy: busyWorkerId == worker.id)
                            .swipeActions(edge: .trailing, allowsFullSwipe: false) {
                                Button(role: .destructive) { workerToRemove = worker } label: {
                                    Label("Remove", systemImage: "trash")
                                }
                                if worker.paused {
                                    Button { Task { await resume(worker) } } label: {
                                        Label("Resume", systemImage: "play.fill")
                                    }
                                    .tint(Color.green)
                                } else {
                                    Button { Task { await pause(worker) } } label: {
                                        Label("Pause", systemImage: "pause.fill")
                                    }
                                    .tint(Color.orange)
                                }
                            }
                            .contextMenu {
                                if worker.paused {
                                    Button { Task { await resume(worker) } } label: { Label("Resume", systemImage: "play.fill") }
                                } else {
                                    Button { Task { await pause(worker) } } label: { Label("Pause", systemImage: "pause.fill") }
                                }
                                Button(role: .destructive) { workerToRemove = worker } label: {
                                    Label("Remove…", systemImage: "trash")
                                }
                            }
                    }
                } header: {
                    Text("Workers")
                } footer: {
                    VStack(alignment: .leading, spacing: 4) {
                        if let workerActionError {
                            Text(workerActionError).foregroundStyle(.red)
                        }
                        Text("Swipe a worker to pause it (it keeps heartbeating but claims no tasks) or remove it (its token is revoked; running tasks go back to the queue).")
                    }
                    .font(.caption2)
                }

                Section("Devices") {
                    ForEach(model.devices) { device in
                        HStack {
                            Image(systemName: device.type == .watch ? "applewatch" : "iphone")
                            VStack(alignment: .leading) {
                                Text(device.name)
                                Text("Last seen \(Format.ago(device.lastSeenAt))").font(.caption).foregroundStyle(.secondary)
                                if let fp = device.publicKeyFingerprint {
                                    Text("Key \(fp)").font(.caption2.monospaced()).foregroundStyle(.tertiary)
                                }
                            }
                            Spacer()
                            if device.isActive {
                                // Borderless: a default-style button makes the whole List row tappable.
                                Button("Revoke", role: .destructive) { deviceToRevoke = device }
                                    .font(.caption)
                                    .buttonStyle(.borderless)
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
            .confirmationDialog(
                "Remove this worker?",
                isPresented: Binding(get: { workerToRemove != nil },
                                     set: { if !$0 { workerToRemove = nil } }),
                titleVisibility: .visible,
                presenting: workerToRemove
            ) { worker in
                Button("Remove \(worker.name)", role: .destructive) { Task { await remove(worker) } }
                Button("Cancel", role: .cancel) { workerToRemove = nil }
            } message: { worker in
                Text("\(worker.name) will stop being able to talk to the backend immediately; its token is revoked. Any task it is running returns to the queue. Pair it again to use it.")
            }
            .confirmationDialog(
                "Revoke this device?",
                isPresented: Binding(get: { deviceToRevoke != nil },
                                     set: { if !$0 { deviceToRevoke = nil } }),
                titleVisibility: .visible,
                presenting: deviceToRevoke
            ) { device in
                Button("Revoke \(device.name)", role: .destructive) { Task { await revoke(device) } }
                Button("Cancel", role: .cancel) { deviceToRevoke = nil }
            } message: { device in
                Text(device.id == model.me?.device?.id
                     ? "This is the iPhone you are holding. It is signed out and has to be paired again."
                     : "\(device.name) is signed out immediately and has to be paired again.")
            }
        }
    }

    // MARK: - Actions (each re-fetches the list; the row shows the server's truth, never a guess)

    private func pause(_ worker: Worker) async {
        await runWorkerAction(worker, label: "pause") { try await model.session.api.pauseWorker(worker.id) }
    }

    private func resume(_ worker: Worker) async {
        await runWorkerAction(worker, label: "resume") { try await model.session.api.resumeWorker(worker.id) }
    }

    private func remove(_ worker: Worker) async {
        workerToRemove = nil
        await runWorkerAction(worker, label: "remove") { try await model.session.api.removeWorker(worker.id) }
    }

    private func runWorkerAction(_ worker: Worker, label: String, _ op: () async throws -> Void) async {
        workerActionError = nil
        busyWorkerId = worker.id
        defer { busyWorkerId = nil }
        do {
            try await op()
        } catch let e as APIError {
            workerActionError = "Couldn't \(label) \(worker.name): \(e.userMessage)"
        } catch let err {
            workerActionError = "Couldn't \(label) \(worker.name): \(err.localizedDescription)"
        }
        await model.refreshWorkers()
    }

    private func revoke(_ device: Device) async {
        try? await model.session.api.revokeDevice(device.id)
        if let d = try? await model.session.api.devices() { model.devices = d }
    }
}

/// One worker: name, online/offline, paused badge, platform, heartbeat, capabilities.
private struct WorkerRow: View {
    let worker: Worker
    let busy: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack {
                Text(worker.name).font(.headline)
                if worker.paused {
                    Text("Paused")
                        .font(.caption2.weight(.semibold))
                        .padding(.horizontal, 6).padding(.vertical, 2)
                        .background(Color.orange.opacity(0.18), in: Capsule())
                        .foregroundStyle(Color.orange)
                        .accessibilityLabel("Paused: claims no tasks")
                }
                Spacer()
                if busy {
                    ProgressView().controlSize(.small)
                } else {
                    Circle().fill(worker.isOnline() ? Color.green : Color.gray).frame(width: 10, height: 10)
                    Text(worker.isOnline() ? "Online" : "Offline").font(.caption).foregroundStyle(.secondary)
                }
            }
            Text(worker.platform).font(.caption).foregroundStyle(.secondary)
            Text("Heartbeat: \(Format.ago(worker.lastHeartbeat))").font(.caption2).foregroundStyle(.secondary)
            if !worker.capabilities.isEmpty {
                Text(worker.capabilities.joined(separator: ", "))
                    .font(.caption2.monospaced()).foregroundStyle(.tertiary)
            }
        }
        .accessibilityElement(children: .combine)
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
