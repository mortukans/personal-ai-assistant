import SwiftUI
import AssistantKit

/// Settings: privacy, memory retention, security, notifications, diagnostics, export/delete,
/// feature flags. Backend URL is configurable here (no hardcoded host).
struct SettingsView: View {
    @EnvironmentObject private var model: AppModel
    @AppStorage(AppConfig.Keys.backendBaseURLOverride) private var backendURL: String = ""
    @AppStorage("ttsMuted") private var muted = false
    @AppStorage("memoryRetentionDays") private var retentionDays: Int = 30
    @State private var confirmSignOut = false
    @State private var confirmDelete = false

    var body: some View {
        NavigationStack {
            Form {
                Section("Backend") {
                    TextField("https://your-backend", text: $backendURL)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .keyboardType(.URL)
                    Text("Current: \(model.config.baseURL.absoluteString)").font(.caption).foregroundStyle(.secondary)
                    Text("Changing this takes effect on next launch.").font(.caption2).foregroundStyle(.tertiary)
                }

                Section("Privacy & memory") {
                    Stepper("Memory retention: \(retentionDays) days", value: $retentionDays, in: 1...365)
                    Text("Conversations and transcripts older than this are purged on the backend.")
                        .font(.caption2).foregroundStyle(.secondary)
                }

                Section("Voice & notifications") {
                    Toggle("Voice input enabled", isOn: $model.voiceEnabled)
                    Toggle("Mute spoken replies", isOn: $muted)
                    Toggle("Push notifications", isOn: $model.pushEnabled)
                    Text("Push is only a signal to refresh; task data is always fetched securely from the backend.")
                        .font(.caption2).foregroundStyle(.secondary)
                }

                Section("Security") {
                    LabeledContent("Session", value: model.me?.device?.name ?? "Paired")
                    LabeledContent("Device ID", value: model.me?.device?.id ?? "—")
                    Text("Tokens are stored in the iOS Keychain (this device only) and never leave it.")
                        .font(.caption2).foregroundStyle(.secondary)
                }

                Section("Diagnostics") {
                    NavigationLink("Diagnostics & logs") { DiagnosticsView() }
                }

                Section("Data") {
                    Button("Export my data") { /* VERIFY: wire to an export endpoint when available */ }
                    Button("Delete all my data", role: .destructive) { confirmDelete = true }
                }

                Section {
                    Button("Sign out", role: .destructive) { confirmSignOut = true }
                }
            }
            .navigationTitle("Settings")
            .confirmationDialog("Sign out of this device?", isPresented: $confirmSignOut, titleVisibility: .visible) {
                Button("Sign out", role: .destructive) { Task { await model.signOut() } }
                Button("Cancel", role: .cancel) {}
            }
            .confirmationDialog("Delete all data? This cannot be undone.", isPresented: $confirmDelete, titleVisibility: .visible) {
                // VERIFY: a delete-account/data endpoint isn't in the current contract; wire when added.
                Button("Delete everything", role: .destructive) { }
                Button("Cancel", role: .cancel) {}
            }
        }
    }
}

struct DiagnosticsView: View {
    @EnvironmentObject private var model: AppModel
    @State private var health: HealthStatus?
    @State private var checking = false
    var body: some View {
        List {
            LabeledContent("Base URL", value: model.config.baseURL.absoluteString)
            LabeledContent("Backend version", value: health?.version ?? "—")
            LabeledContent("Backend status", value: health?.status ?? "unknown")
            Button(checking ? "Checking…" : "Run health check") { Task { await check() } }
                .disabled(checking)
        }
        .navigationTitle("Diagnostics")
    }
    private func check() async {
        checking = true; defer { checking = false }
        health = try? await model.session.api.health()
        model.health = health
    }
}
