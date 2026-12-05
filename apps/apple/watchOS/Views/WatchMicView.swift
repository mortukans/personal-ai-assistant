import SwiftUI
import AssistantKit

/// Main watch screen (BUILD_SPEC §13): mic button → transcript with Confirm / Retry → answer
/// (shown + spoken) or proposed task with Run / Cancel → task created. Every phase of
/// `WatchMicPhase` is rendered; offline/error states say plainly that nothing was sent.
struct WatchMicView: View {
    @ObservedObject var vm: WatchMicViewModel
    @AppStorage("watchMuted") private var muted = false

    var body: some View {
        ScrollView {
            VStack(spacing: 10) {
                if showsMicButton { micButton }

                switch vm.phase {
                case .idle:
                    EmptyView()
                case .recording:
                    WatchWaveform(level: vm.recorder.level)
                    Text("Listening… \(Int(vm.recorder.elapsed))s").font(.caption2).foregroundStyle(.secondary)
                case .transcribing:
                    ProgressView("Transcribing…")
                case .confirmTranscript(let text):
                    transcriptBlock(text)
                    HStack {
                        Button(role: .cancel) { vm.retry() } label: { Label("Retry", systemImage: "arrow.counterclockwise") }
                        Button { Task { await vm.confirmTranscript() } } label: { Label("Confirm", systemImage: "checkmark") }
                            .buttonStyle(.borderedProminent)
                    }
                    .labelStyle(.iconOnly)
                    .font(.title3)
                    Text("Confirm sends it. Nothing is sent yet.").font(.caption2).foregroundStyle(.secondary)
                case .sending:
                    if let t = vm.transcript { transcriptBlock(t) }
                    ProgressView("Asking…")
                case .answer(let text):
                    if let t = vm.transcript { transcriptBlock(t) }
                    HStack(alignment: .top) {
                        Text(text).font(.footnote)
                        Spacer()
                        Button { Task { await vm.speakResponse(text, muted: muted) } } label: {
                            Image(systemName: muted ? "speaker.slash" : "speaker.wave.2")
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("Play spoken reply")
                    }
                case .proposedTask(let proposed):
                    VStack(alignment: .leading, spacing: 4) {
                        Label("Proposed task", systemImage: "hammer").font(.caption2).foregroundStyle(.secondary)
                        Text(proposed.displayLine).font(.footnote).fixedSize(horizontal: false, vertical: true)
                        if let reason = proposed.reason, !reason.isEmpty {
                            Text(reason).font(.caption2).foregroundStyle(.secondary)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    HStack {
                        Button(role: .cancel) { vm.cancelProposal() } label: { Label("Cancel", systemImage: "xmark") }
                        Button { Task { await vm.runProposedTask() } } label: { Label("Run", systemImage: "play.fill") }
                            .buttonStyle(.borderedProminent)
                    }
                    .labelStyle(.iconOnly)
                    .font(.title3)
                    Text("Run creates the task on your PC.").font(.caption2).foregroundStyle(.secondary)
                case .creatingTask:
                    ProgressView("Creating task…")
                case .taskCreated(let shortId):
                    Label("Task \(shortId) created", systemImage: "checkmark.circle")
                        .font(.caption).foregroundStyle(.green)
                    Text("Tracked under Tasks.").font(.caption2).foregroundStyle(.secondary)
                case .offline:
                    Label("Offline — not sent. Try again.", systemImage: "wifi.slash")
                        .font(.caption).foregroundStyle(.orange).multilineTextAlignment(.center)
                    Button("Start over") { vm.reset() }
                case .denied:
                    Text("Mic is off. Enable microphone access in Settings on the watch.")
                        .font(.caption2).foregroundStyle(.secondary).multilineTextAlignment(.center)
                case .error(let m):
                    Label(m, systemImage: "exclamationmark.triangle").font(.caption).foregroundStyle(.red)
                    Button("Start over") { vm.reset() }
                }
            }
            .padding(.horizontal, 6)
        }
        .onAppear { vm.refreshVoiceMode() }
    }

    private var showsMicButton: Bool {
        vm.phase == .recording || vm.phase.canStartRecording || vm.phase == .denied
    }

    private func transcriptBlock(_ text: String) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text("You said").font(.caption2).foregroundStyle(.secondary)
            Text(text).font(.footnote).fixedSize(horizontal: false, vertical: true)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private var micButton: some View {
        Button { Task { await vm.toggle() } } label: {
            ZStack {
                Circle().fill(vm.phase == .recording ? Color.red : Color.accentColor).frame(width: 72, height: 72)
                Image(systemName: vm.phase == .recording ? "stop.fill" : "mic.fill")
                    .font(.title2).foregroundStyle(.white)
            }
        }
        .buttonStyle(.plain)
        .disabled({ if case .textOnlyFallback = vm.voiceMode { return true } else { return false } }())
        .accessibilityLabel(vm.phase == .recording ? "Stop and transcribe" : "Hold to talk")
    }
}

/// Compact waveform for the small screen.
struct WatchWaveform: View {
    let level: Float
    var body: some View {
        HStack(spacing: 2) {
            ForEach(0..<16, id: \.self) { i in
                Capsule().fill(.red)
                    .frame(width: 2, height: max(3, CGFloat(level) * 20 + CGFloat((i % 4) + 1) * 2))
            }
        }
        .frame(height: 24)
        .accessibilityHidden(true)
    }
}
