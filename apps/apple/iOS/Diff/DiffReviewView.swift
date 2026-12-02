import SwiftUI
import AssistantKit

/// File-level diff review. The worker captures the real `git diff`; here we present the file-level
/// summary from the verified result. The full patch is fetched lazily by artifact ref.
///
/// VERIFY: a blob-fetch endpoint for `diff-ref:` artifacts isn't in the current OpenAPI contract
/// (artifacts are blob-store refs). When the backend exposes one, wire `loadPatch()` to it. Until
/// then we show the authoritative file-level summary, which is what the contract guarantees.
struct DiffReviewView: View {
    let result: CodingResult
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            List {
                Section {
                    if let branch = result.branch {
                        Label(branch, systemImage: "arrow.triangle.branch").font(.callout.monospaced())
                    }
                    if let summary = result.summary { Text(summary) }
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
                            Label("\(t.commandId): exit \(t.exitCode)",
                                  systemImage: t.isGreen ? "checkmark.seal" : "xmark.octagon")
                                .foregroundStyle(t.isGreen ? .green : .red)
                        }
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
        }
    }
}
