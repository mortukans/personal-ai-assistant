import SwiftUI
import AVFoundation
import AssistantKit

@MainActor
final class ChatViewModel: ObservableObject {
    @Published var messages: [Message] = []
    @Published var draft: String = ""
    @Published var voiceMode: VoiceInputMode = .requestPermission
    @Published var transcribing = false
    @Published var sending = false
    @Published var banner: String?        // honest status (e.g. offline), never a fake "sent"
    @Published private(set) var conversationId: String?

    let recorder = AudioRecorder(maxDuration: 30)
    private let api: APIClient
    /// Read live on every evaluation so the Settings toggle applies immediately (never captured once).
    private let voiceEnabled: @MainActor () -> Bool
    private var player: AVAudioPlayer?

    init(api: APIClient, voiceEnabled: @escaping @MainActor () -> Bool) {
        self.api = api
        self.voiceEnabled = voiceEnabled
    }

    func onAppear() async {
        refreshVoiceMode()
        if conversationId == nil {
            conversationId = try? await api.createConversation().id
        }
        if let id = conversationId { messages = (try? await api.messages(conversationId: id)) ?? [] }
    }

    func refreshVoiceMode() {
        voiceMode = VoiceFallbackPolicy.mode(permission: AudioRecorder.currentPermission(),
                                             voiceFeatureEnabled: voiceEnabled())
    }

    // MARK: - Text send

    func send() async {
        let text = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty, let id = conversationId else { return }
        sending = true; defer { sending = false }
        draft = ""
        // Optimistic local echo of the USER message only (our own words, not a system claim).
        let localUser = Message(id: "local-\(UUID().uuidString)", conversationId: id, role: .user,
                                content: text, createdAt: Date(), provider: nil)
        messages.append(localUser)
        do {
            let reply = try await api.postMessage(conversationId: id, content: text)
            messages.append(reply)
            banner = nil
        } catch let e as APIError {
            banner = e.userMessage            // tell the truth; the user message stays, no fake reply
        } catch {
            banner = "Couldn't send. \(error.localizedDescription)"
        }
    }

    // MARK: - Voice

    func startRecording() async {
        refreshVoiceMode()
        switch voiceMode {
        case .requestPermission:
            let granted = await AudioRecorder.requestPermission()
            voiceMode = VoiceFallbackPolicy.mode(permission: granted, voiceFeatureEnabled: voiceEnabled())
            if granted == .granted { try? recorder.start() }
        case .voiceAvailable:
            do { try recorder.start() }
            catch { banner = "Microphone unavailable — type your request instead." }
        case .textOnlyFallback(let reason):
            banner = reason
        }
    }

    /// Stops recording, uploads for transcription, and puts the transcript in the draft field so the
    /// user can review BEFORE sending (we never auto-submit a transcript).
    func stopAndTranscribe() async {
        guard let url = recorder.stop() else { return }
        transcribing = true; defer { transcribing = false }
        do {
            let result = try await api.transcribe(audioFileURL: url, contentType: "audio/m4a")
            draft = result.transcript
            if (result.confidence ?? 1) < 0.5 { banner = "Low-confidence transcript — please check it." }
        } catch let e as APIError {
            banner = e.userMessage
        } catch {
            banner = "Transcription failed. \(error.localizedDescription)"
        }
        try? FileManager.default.removeItem(at: url)
    }

    func cancelRecording() { recorder.cancel() }

    /// Speak an assistant message (TTS). Respects a mute flag the caller passes.
    func speak(_ message: Message, muted: Bool) async {
        guard !muted else { return }
        do {
            let data = try await api.speech(text: message.content)
            player = try AVAudioPlayer(data: data)
            player?.play()
        } catch { /* playback is best-effort; silent failure is acceptable for TTS */ }
    }
}
