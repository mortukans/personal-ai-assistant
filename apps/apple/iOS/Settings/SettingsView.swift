import SwiftUI
import AssistantKit

/// Settings: privacy, memory retention, security, notifications, diagnostics, export/delete,
/// feature flags. Backend URL is configurable here (no hardcoded host).
///
/// Export → `GET /v1/me/export` written to a temp JSON file and offered through a `ShareLink`.
/// Delete → `DELETE /v1/me` after the confirmation dialog, then local sign-out (BUILD_SPEC §14).
struct SettingsView: View {
    @EnvironmentObject private var model: AppModel
    @AppStorage("ttsMuted") private var muted = false
    @AppStorage("memoryRetentionDays") private var retentionDays: Int = 30
    @State private var urlText = ""
    @State private var urlError: String?
    @State private var applyingURL = false
    @State private var confirmSignOut = false
    @State private var confirmDelete = false
    @State private var exporting = false
    @State private var exportURL: URL?
    @State private var dataError: String?
    @State private var deleting = false

    private var urlUnchanged: Bool {
        urlText.trimmingCharacters(in: .whitespacesAndNewlines) == model.config.baseURL.absoluteString
    }

    var body: some View {
        NavigationStack {
            Form {
                Section("Backend") {
                    TextField("https://your-backend", text: $urlText)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .keyboardType(.URL)
                    if let urlError {
                        Text(urlError).font(.caption).foregroundStyle(.red)
                    }
                    Button(applyingURL ? "Applying…" : "Apply") { Task { await applyURL() } }
                        .disabled(applyingURL || urlUnchanged)
                    Text("Current: \(model.config.baseURL.absoluteString)").font(.caption).foregroundStyle(.secondary)
                    Text("Applies immediately — no relaunch. Use https:// (e.g. Tailscale) for anything but localhost. Your session stays; if the new host rejects it, you'll be asked to pair again.")
                        .font(.caption2).foregroundStyle(.tertiary)
                }

                Section("Privacy & memory") {
                    Stepper("Memory retention: \(retentionDays) days", value: $retentionDays, in: 1...365)
                        .disabled(true)
                    Text("Not available yet: the backend keeps conversations until you use \"Delete all my data\". Voice clips are not stored unless the backend is configured to.")
                        .font(.caption2).foregroundStyle(.secondary)
                }

                Section("Voice & notifications") {
                    Toggle("Voice input enabled", isOn: $model.voiceEnabled)
                    Toggle("Mute spoken replies", isOn: $muted)
                    Toggle("Push notifications", isOn: .constant(false)).disabled(true)
                    LabeledContent("APNs token", value: model.pushStatus.summary)
                    Text("Push is not available in this build yet. The app refreshes when you open it.")
                        .font(.caption2).foregroundStyle(.secondary)
                }

                Section("Security") {
                    LabeledContent("Session", value: model.me?.device?.name ?? "Paired")
                    LabeledContent("Device ID", value: model.me?.device?.id ?? "—")
                    LabeledContent("Device key", value: model.deviceKeyFingerprint ?? "—")
                    if let server = model.me?.device?.publicKeyFingerprint {
                        LabeledContent("Key on server", value: server)
                    }
                    Text("Tokens and the device's P-256 private key are stored in the iOS Keychain (this device only, never synced) and never leave it. The key fingerprint should match the one the backend shows.")
                        .font(.caption2).foregroundStyle(.secondary)
                }

                Section("Diagnostics") {
                    NavigationLink("Diagnostics & logs") { DiagnosticsView() }
                }

                Section {
                    Button(exporting ? "Exporting…" : "Export my data") { Task { await exportData() } }
                        .disabled(exporting || deleting)
                    if let exportURL {
                        ShareLink(item: exportURL) {
                            Label("Share \(exportURL.lastPathComponent)", systemImage: "square.and.arrow.up")
                        }
                    }
                    Button(deleting ? "Deleting…" : "Delete all my data", role: .destructive) { confirmDelete = true }
                        .disabled(exporting || deleting)
                } header: {
                    Text("Data")
                } footer: {
                    VStack(alignment: .leading, spacing: 4) {
                        if let dataError { Text(dataError).foregroundStyle(.red) }
                        Text("Export downloads everything the backend holds for you as one JSON file (never tokens or provider keys). Delete removes it all on the backend, revokes every device and PC, and signs this iPhone out.")
                    }
                    .font(.caption2)
                }

                Section {
                    Button("Sign out", role: .destructive) { confirmSignOut = true }
                }
            }
            .navigationTitle("Settings")
            .onAppear { if urlText.isEmpty { urlText = model.config.baseURL.absoluteString } }
            .confirmationDialog("Sign out of this device?", isPresented: $confirmSignOut, titleVisibility: .visible) {
                Button("Sign out", role: .destructive) { Task { await model.signOut() } }
                Button("Cancel", role: .cancel) {}
            }
            .confirmationDialog("Delete all data? This cannot be undone.", isPresented: $confirmDelete, titleVisibility: .visible) {
                Button("Delete everything", role: .destructive) { Task { await deleteEverything() } }
                Button("Cancel", role: .cancel) {}
            } message: {
                Text("Every task, conversation, project, device and PC pairing is deleted on the backend. You will need to pair again from scratch.")
            }
        }
    }

    /// Validate, persist and rebuild the session (same path as Onboarding) — no relaunch needed.
    private func applyURL() async {
        urlError = nil
        let url: URL
        do { url = try AppConfig.validatedBackendURL(urlText) }
        catch let e as BackendURLValidationError { urlError = e.userMessage; return }
        catch let err { urlError = err.localizedDescription; return }
        applyingURL = true; defer { applyingURL = false }
        await model.setBackendURL(url)
        urlText = model.config.baseURL.absoluteString
        if model.health == nil {
            urlError = "Saved, but the backend didn't answer a health check at this URL yet."
        }
    }

    // MARK: - Export / delete (BUILD_SPEC §14)

    /// Fetches the export and writes it to `assistant-export-<date>.json` in the temp directory;
    /// the ShareLink appears once the file exists. Nothing is shared without a tap.
    private func exportData() async {
        dataError = nil
        exporting = true; defer { exporting = false }
        do {
            let data = try await model.session.api.exportMyData()
            let url = FileManager.default.temporaryDirectory
                .appendingPathComponent("assistant-export-\(Self.exportStamp()).json")
            try data.write(to: url, options: [.atomic])
            exportURL = url
        } catch let e as APIError {
            dataError = "Export failed: \(e.userMessage)"
        } catch let err {
            dataError = "Export failed: \(err.localizedDescription)"
        }
    }

    /// `DELETE /v1/me`, then sign out locally. On failure nothing is deleted and the session stays.
    private func deleteEverything() async {
        dataError = nil
        deleting = true; defer { deleting = false }
        do {
            try await model.deleteAllMyData()
        } catch let e as APIError {
            dataError = "Nothing was deleted: \(e.userMessage)"
        } catch let err {
            dataError = "Nothing was deleted: \(err.localizedDescription)"
        }
    }

    /// `20261204-153000` — file-name safe, sorts chronologically.
    private static func exportStamp(_ date: Date = Date()) -> String {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.timeZone = TimeZone(secondsFromGMT: 0)
        f.dateFormat = "yyyyMMdd-HHmmss"
        return f.string(from: date)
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
            LabeledContent("APNs registration", value: model.pushStatus.summary)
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
