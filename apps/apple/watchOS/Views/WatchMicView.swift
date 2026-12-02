import SwiftUI
import AssistantKit

/// Main watch screen: microphone button + recording/waveform state + transcript + response.
struct WatchMicView: View {
    @ObservedObject var vm: WatchMicViewModel
    @AppStorage("watchMuted") private var muted = false

    var body: some View {
        ScrollView {
            VStack(spacing: 10) {
                micButton

                switch vm.phase {
                case .recording:
                    WatchWaveform(level: vm.recorder.level)
                    Text("Listening… \(Int(vm.recorder.elapsed))s").font(.caption2).foregroundStyle(.secondary)
                case .transcribing:
                    ProgressView("Transcribing…")
                case .submitting:
                    ProgressView("Sending…")
                case .offline:
                    Label("Offline — not sent. Try again.", systemImage: "wifi.slash")
                        .font(.caption).foregroundStyle(.orange).multilineTextAlignment(.center)
                    Button("Retry") { Task { await vm.startRecording() } }
                case .denied:
                    Text("Mic is off. Enable microphone access in Settings on the watch.")
                        .font(.caption2).foregroundStyle(.secondary).multilineTextAlignment(.center)
                case .error(let m):
                    Label(m, systemImage: "exclamationmark.triangle").font(.caption).foregroundStyle(.red)
                    Button("Retry") { vm.reset() }
                case .idle, .done:
                    EmptyView()
                }

                if let transcript = vm.transcript, !transcript.isEmpty {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("You said").font(.caption2).foregroundStyle(.secondary)
                        Text(transcript).font(.footnote)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }

                if let response = vm.responseText {
                    HStack {
                        Text(response).font(.footnote).foregroundStyle(.secondary)
                        Spacer()
                        Button { Task { await vm.speakResponse(response, muted: muted) } } label: {
                            Image(systemName: muted ? "speaker.slash" : "speaker.wave.2")
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("Play spoken reply")
                    }
                }
            }
            .padding(.horizontal, 6)
        }
        .onAppear { vm.refreshVoiceMode() }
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
        .accessibilityLabel(vm.phase == .recording ? "Stop and send" : "Hold to talk")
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
