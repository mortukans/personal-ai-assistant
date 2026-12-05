import SwiftUI
import AssistantKit

/// Diff review (BUILD_SPEC §11). The worker uploads the real `git diff` (`kind == diff`) and each
/// allowlisted command's output (`kind == log`) as artifacts before submitting the result. This
/// screen keeps the file-level summary from the verified result, fetches the patch text via
/// `GET /v1/tasks/{id}/artifacts/{artifact_id}` and renders it monospaced with +/- tinting, and
/// lets each log be opened the same way. When no diff artifact exists it says so — the button that
/// opens this screen is never hidden.
struct DiffReviewView: View {
    @EnvironmentObject private var model: AppModel
    @Environment(\.dismiss) private var dismiss
    let detail: TaskDetail
    let result: CodingResult

    @State private var artifacts: [ArtifactMeta]
    @State private var selectedId: String?
    @State private var textById: [String: String] = [:]
    @State private var loadingId: String?
    @State private var loadError: String?

    /// Lines beyond this are not rendered (a "truncated" note is shown instead).
    private static let maxLines = 4000

    init(detail: TaskDetail, result: CodingResult) {
        self.detail = detail
        self.result = result
        _artifacts = State(initialValue: detail.artifacts)
        _selectedId = State(initialValue: detail.diffArtifact?.id ?? detail.artifacts.first?.id)
    }

    private var diffArtifact: ArtifactMeta? { artifacts.first { $0.kind == .diff } }
    private var selected: ArtifactMeta? { artifacts.first { $0.id == selectedId } }
    private var selectedText: String? { selectedId.flatMap { textById[$0] } }

    var body: some View {
        NavigationStack {
            List {
                Section {
                    if let branch = result.branch ?? detail.branch {
                        Label(branch, systemImage: "arrow.triangle.branch").font(.callout.monospaced())
                    }
                    if let summary = result.summary { Text(summary) }
                    if let err = result.error, !err.isEmpty {
                        Label(err, systemImage: "exclamationmark.triangle").font(.caption).foregroundStyle(.red)
                    }
                }

                Section("Changed files (\(result.changedFileCount))") {
                    ForEach(result.filesChanged ?? [], id: \.self) { file in
                        HStack {
                            Image(systemName: "doc.text")
                            Text(file).font(.callout.monospaced()).lineLimit(1).truncationMode(.head)
                        }
                        .accessibilityLabel("Changed file \(file)")
                    }
                }

                if let tests = result.testResults, !tests.isEmpty {
                    Section("Test evidence") {
                        ForEach(tests, id: \.commandId) { t in
                            Label("\(t.commandId): \(t.passed ?? 0) passed, \(t.failed ?? 0) failed (exit \(t.exitCode))",
                                  systemImage: t.isGreen ? "checkmark.seal" : "xmark.octagon")
                                .foregroundStyle(t.isGreen ? Color.green : Color.red)
                        }
                    }
                }

                Section("Artifacts") {
                    if diffArtifact == nil {
                        Label("No diff was uploaded for this task", systemImage: "doc.badge.ellipsis")
                            .foregroundStyle(.secondary)
                        Text(artifacts.isEmpty
                             ? "The worker uploads the patch only when something changed and the upload succeeded; the result's error notes a failed upload."
                             : "Only command logs were uploaded.")
                            .font(.caption2).foregroundStyle(.tertiary)
                    }
                    if !artifacts.isEmpty {
                        artifactPicker
                    }
                }

                if let artifact = selected {
                    Section {
                        if loadingId == artifact.id {
                            ProgressView("Loading \(artifact.name)…")
                        } else if let text = selectedText {
                            artifactLines(text, isDiff: artifact.kind == .diff)
                        } else if let loadError {
                            Label(loadError, systemImage: "exclamationmark.triangle").foregroundStyle(.red)
                            Button("Try again") { Task { await load(artifact.id, force: true) } }
                        }
                    } header: {
                        Text("\(artifact.name) · \(Self.size(artifact.size))")
                    }
                }

                Section {
                    // Review only — the UI never pushes/commits on its own. git_push needs a fresh
                    // approval surfaced as an ApprovalCard elsewhere (BUILD_SPEC §7).
                    Label(result.pushed == true ? "Pushed to origin" : "Not pushed — commit/push need a separate approval",
                          systemImage: result.pushed == true ? "arrow.up.circle" : "lock")
                        .font(.caption).foregroundStyle(.secondary)
                }
            }
            .navigationTitle("Diff review")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } } }
            .task { await refreshArtifacts() }
            .task(id: selectedId) {
                if let id = selectedId { await load(id, force: false) }
            }
        }
    }

    @ViewBuilder private var artifactPicker: some View {
        if artifacts.count <= 3 {
            Picker("Artifact", selection: $selectedId) {
                ForEach(artifacts) { a in Text(Self.label(a)).tag(Optional(a.id)) }
            }
            .pickerStyle(.segmented)
            .labelsHidden()
        } else {
            Picker("Artifact", selection: $selectedId) {
                ForEach(artifacts) { a in Text(Self.label(a)).tag(Optional(a.id)) }
            }
        }
    }

    private static func label(_ a: ArtifactMeta) -> String {
        switch a.kind {
        case .diff: return "Diff"
        case .log: return a.name.hasSuffix(".log") ? String(a.name.dropLast(4)) : a.name
        case .result, .unknown: return a.name
        }
    }

    private static func size(_ bytes: Int) -> String {
        ByteCountFormatter.string(fromByteCount: Int64(bytes), countStyle: .file)
    }

    /// Re-list from the server so a detail cached before the uploads still shows them.
    private func refreshArtifacts() async {
        guard let fresh = try? await model.session.api.artifacts(taskId: detail.id) else { return }
        artifacts = fresh
        if selected == nil {
            selectedId = fresh.first { $0.kind == .diff }?.id ?? fresh.first?.id
        }
    }

    private func load(_ id: String, force: Bool) async {
        if !force, textById[id] != nil { return }
        loadingId = id; defer { if loadingId == id { loadingId = nil } }
        loadError = nil
        do {
            textById[id] = try await model.session.api.artifactText(taskId: detail.id, artifactId: id)
        } catch let e as APIError {
            loadError = e.userMessage
        } catch let err {
            loadError = err.localizedDescription
        }
    }

    // MARK: - Line rendering

    /// Monospaced lines as individual List rows (lazy), capped at `maxLines`. Kept as a
    /// @ViewBuilder helper (not a custom View) so List flattens the ForEach into rows and the
    /// per-row background applies. Diff tinting: `+` green, `-` red, hunk/file headers secondary;
    /// logs are rendered untinted.
    @ViewBuilder private func artifactLines(_ text: String, isDiff: Bool) -> some View {
        let lines = text.split(separator: "\n", omittingEmptySubsequences: false).map(String.init)
        ForEach(Array(lines.prefix(Self.maxLines).enumerated()), id: \.offset) { item in
            Text(item.element.isEmpty ? " " : item.element)
                .font(.system(.caption, design: .monospaced))
                .foregroundStyle(isDiff ? DiffLineStyle.tint(item.element) : Color.primary)
                .frame(maxWidth: .infinity, alignment: .leading)
                .listRowBackground(isDiff ? DiffLineStyle.background(item.element) : nil)
                .listRowInsets(EdgeInsets(top: 1, leading: 12, bottom: 1, trailing: 12))
        }
        if lines.count > Self.maxLines {
            Text("Truncated: showing the first \(Self.maxLines) of \(lines.count) lines.")
                .font(.caption).foregroundStyle(.secondary)
        }
    }
}

/// Pure colour mapping for unified-diff lines (header lines are checked before +/- so `+++`/`---`
/// file markers read as headers, not as changes).
enum DiffLineStyle {
    static func isHeader(_ line: String) -> Bool {
        line.hasPrefix("diff --git") || line.hasPrefix("@@") || line.hasPrefix("index ")
            || line.hasPrefix("+++ ") || line.hasPrefix("--- ")
            || line.hasPrefix("new file mode") || line.hasPrefix("deleted file mode")
            || line.hasPrefix("rename from") || line.hasPrefix("rename to")
            || line.hasPrefix("similarity index") || line.hasPrefix("Binary files")
    }

    static func tint(_ line: String) -> Color {
        if isHeader(line) { return Color.secondary }
        if line.hasPrefix("+") { return Color.green }
        if line.hasPrefix("-") { return Color.red }
        return Color.primary
    }

    static func background(_ line: String) -> Color? {
        if isHeader(line) { return nil }
        if line.hasPrefix("+") { return Color.green.opacity(0.12) }
        if line.hasPrefix("-") { return Color.red.opacity(0.12) }
        return nil
    }
}
