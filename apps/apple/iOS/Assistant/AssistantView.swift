import SwiftUI
import AssistantKit

/// Assistant tab. Pulls the live view-model off the AppModel so it is bound to the real API.
struct AssistantView: View {
    @EnvironmentObject private var model: AppModel
    var body: some View { AssistantChatView(vm: model.chat) }
}

/// Assistant: threaded chat, text + voice entry, transcripts.
struct AssistantChatView: View {
    @ObservedObject var vm: ChatViewModel
    @AppStorage("ttsMuted") private var muted = false
    @FocusState private var inputFocused: Bool

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                if let banner = vm.banner {
                    BannerView(text: banner) { vm.banner = nil }
                }
                transcript
                if let proposed = vm.proposedTask {
                    ProposedTaskCard(proposed: proposed, busy: vm.creatingTask,
                                     create: { await vm.createProposedTask() },
                                     dismiss: { vm.dismissProposedTask() })
                        .padding(.horizontal)
                        .padding(.bottom, 8)
                }
                composer
            }
            .navigationTitle("Assistant")
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button { muted.toggle() } label: {
                        Image(systemName: muted ? "speaker.slash" : "speaker.wave.2")
                    }
                    .accessibilityLabel(muted ? "Unmute spoken replies" : "Mute spoken replies")
                }
            }
        }
        .task { await vm.onAppear() }
    }

    private var transcript: some View {
        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 12) {
                    ForEach(vm.messages) { msg in
                        MessageBubble(message: msg, speak: { await vm.speak(msg, muted: muted) })
                            .id(msg.id)
                    }
                }
                .padding()
            }
            // Return adds a line in the composer; without this the keyboard stays over the tab bar.
            .scrollDismissesKeyboard(.immediately)
            .onChange(of: vm.messages.count) {
                if let last = vm.messages.last { withAnimation { proxy.scrollTo(last.id, anchor: .bottom) } }
            }
        }
    }

    private var composer: some View {
        VStack(spacing: 8) {
            if vm.recorder.isRecording {
                RecordingIndicator(level: vm.recorder.level, elapsed: vm.recorder.elapsed)
            }
            if vm.transcribing { ProgressView("Transcribing…") }

            HStack(spacing: 10) {
                TextField("Ask or instruct…", text: $vm.draft, axis: .vertical)
                    .lineLimit(1...4)
                    .textFieldStyle(.roundedBorder)
                    .focused($inputFocused)

                if VoiceFallbackPolicy.showsMicButton(vm.voiceMode) {
                    micButton
                }

                Button { Task { await vm.send() } } label: {
                    Image(systemName: "arrow.up.circle.fill").font(.title2)
                }
                .disabled(vm.draft.trimmingCharacters(in: .whitespaces).isEmpty || vm.sending)
                .accessibilityLabel("Send")
            }

            if case .textOnlyFallback(let reason) = vm.voiceMode {
                Text(reason).font(.caption).foregroundStyle(.secondary)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
        .padding()
        .background(.bar)
    }

    private var micButton: some View {
        Button {
            Task {
                if vm.recorder.isRecording { await vm.stopAndTranscribe() }
                else { await vm.startRecording() }
            }
        } label: {
            Image(systemName: vm.recorder.isRecording ? "stop.circle.fill" : "mic.circle.fill")
                .font(.title2)
                .foregroundStyle(vm.recorder.isRecording ? .red : .accentColor)
        }
        .accessibilityLabel(vm.recorder.isRecording ? "Stop recording and transcribe" : "Start voice input")
    }
}

private struct MessageBubble: View {
    let message: Message
    let speak: () async -> Void
    var body: some View {
        HStack {
            if message.role == .user { Spacer(minLength: 40) }
            VStack(alignment: .leading, spacing: 4) {
                Text(message.content)
                    .padding(10)
                    .background(bubbleColor, in: RoundedRectangle(cornerRadius: 14))
                    .foregroundStyle(message.role == .user ? Color.white : Color.primary)
                if message.role == .assistant {
                    HStack(spacing: 8) {
                        if let p = message.provider {
                            Text(p).font(.caption2).foregroundStyle(.secondary)
                        }
                        Button { Task { await speak() } } label: {
                            Image(systemName: "speaker.wave.2").font(.caption2)
                        }
                        .accessibilityLabel("Play spoken reply")
                    }
                }
            }
            if message.role == .assistant { Spacer(minLength: 40) }
        }
        .accessibilityElement(children: .combine)
        .accessibilityLabel("\(message.role == .user ? "You" : "Assistant"): \(message.content)")
    }
    private var bubbleColor: Color {
        message.role == .user ? Color.accentColor : Color(.secondarySystemBackground)
    }
}

/// Inline card for a task the assistant proposed (BUILD_SPEC §13). Shows exactly what would be
/// created — project, instruction, capabilities, runtime cap, review flag — and only
/// **Create task** sends `POST /v1/tasks`; **Dismiss** creates nothing.
struct ProposedTaskCard: View {
    let proposed: ProposedTask
    let busy: Bool
    let create: () async -> Void
    let dismiss: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Label("Proposed task", systemImage: "hammer")
                .font(.caption.weight(.semibold)).foregroundStyle(.secondary)
            Text(proposed.displayLine)
                .font(.subheadline.weight(.semibold))
                .fixedSize(horizontal: false, vertical: true)
            if let reason = proposed.reason, !reason.isEmpty {
                Text(reason).font(.caption).foregroundStyle(.secondary)
            }
            HStack(spacing: 6) {
                ForEach(proposed.requestedCapabilities, id: \.self) { cap in
                    Text(cap.displayName).font(.caption2)
                        .padding(.horizontal, 6).padding(.vertical, 2)
                        .background(cap.riskClass.tint.opacity(0.15), in: Capsule())
                }
            }
            Text("Cap \(proposed.maxRuntimeSeconds / 60) min · \(proposed.requiresReview ? "review required" : "no review")")
                .font(.caption2).foregroundStyle(.secondary)
            HStack {
                Button(role: .cancel) { dismiss() } label: {
                    Text("Dismiss").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
                .disabled(busy)
                Button { Task { await create() } } label: {
                    if busy { ProgressView().frame(maxWidth: .infinity) }
                    else { Text("Create task").frame(maxWidth: .infinity) }
                }
                .buttonStyle(.borderedProminent)
                .disabled(busy)
            }
        }
        .padding()
        .background(Color(.secondarySystemBackground), in: RoundedRectangle(cornerRadius: 14))
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Proposed task: \(proposed.displayLine)")
    }
}

struct BannerView: View {
    let text: String
    let dismiss: () -> Void
    var body: some View {
        HStack {
            Image(systemName: "info.circle")
            Text(text).font(.footnote)
            Spacer()
            Button(action: dismiss) { Image(systemName: "xmark") }
                .accessibilityLabel("Dismiss")
        }
        .padding(10)
        .background(.yellow.opacity(0.2))
        .foregroundStyle(.primary)
    }
}
