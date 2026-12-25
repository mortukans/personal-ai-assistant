import SwiftUI
import Combine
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
    /// A task the assistant proposed for the last turn (BUILD_SPEC §13). Shown as an inline card
    /// with Create task / Dismiss; nothing exists server-side until the user taps Create.
    @Published private(set) var proposedTask: ProposedTask?
    @Published private(set) var creatingTask = false

    let recorder = AudioRecorder(maxDuration: 30)
    private let api: APIClient
    /// Read live on every evaluation so the Settings toggle applies immediately (never captured once).
    private let voiceEnabled: @MainActor () -> Bool
    /// Resolves the worker of a project (from the app's cached project list) so a created task is
    /// bound to its worker like the composer does; nil when unknown (the backend binds it anyway).
    private let workerForProject: @MainActor (String) -> String?
    /// Called after the server confirmed a task created from a proposal (AppModel refreshes Tasks).
    private let onTaskCreated: @MainActor () async -> Void
    private var player: AVAudioPlayer?
    /// The last task body sent, so a second tap after an error cannot create the task twice.
    private var lastCreateAttempt: TaskCreate?
    private var recorderChanges: AnyCancellable?

    init(api: APIClient,
         voiceEnabled: @escaping @MainActor () -> Bool,
         workerForProject: @escaping @MainActor (String) -> String? = { _ in nil },
         onTaskCreated: @escaping @MainActor () async -> Void = {}) {
        self.api = api
        self.voiceEnabled = voiceEnabled
        self.workerForProject = workerForProject
        self.onTaskCreated = onTaskCreated
        // The recorder is a nested ObservableObject; without this its timer and meter never redraw.
        recorderChanges = recorder.objectWillChange.sink { [weak self] in self?.objectWillChange.send() }
        // The cap ended the recording: continue exactly like a manual stop (transcript → draft).
        recorder.onAutoStop = { [weak self] url in
            Task { @MainActor in await self?.handleAutoStop(url) }
        }
    }

    func onAppear() async {
        refreshVoiceMode()
        if conversationId == nil {
            // Resume the newest conversation; the first turn creates one when there is none.
            conversationId = (try? await api.conversations())?.first?.id
        }
        // Runs on every visit to the tab. Offline, or while a turn is in flight, the server copy is
        // missing or older than what is on screen, so it must not replace it.
        let shown = messages
        if let id = conversationId, !sending, let fetched = try? await api.messages(conversationId: id),
           !sending, messages == shown {
            messages = fetched
        }
    }

    func refreshVoiceMode() {
        voiceMode = VoiceFallbackPolicy.mode(permission: AudioRecorder.currentPermission(),
                                             voiceFeatureEnabled: voiceEnabled())
    }

    // MARK: - Text send (the intent step)

    /// `POST /v1/assistant/turns {source: "phone"}`: an answer is appended as the assistant
    /// message; a proposed task becomes the inline card. The user message stays on failure and no
    /// reply is invented.
    func send() async {
        let text = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return }
        sending = true; defer { sending = false }
        draft = ""
        // Optimistic local echo of the USER message only (our own words, not a system claim).
        let localUser = Message(id: "local-\(UUID().uuidString)", conversationId: conversationId, role: .user,
                                content: text, createdAt: Date(), provider: nil)
        messages.append(localUser)
        do {
            let turn = try await api.assistantTurn(
                AssistantTurnRequest(text: text, conversationId: conversationId, source: .phone))
            conversationId = turn.conversationId
            if let proposed = turn.proposedTask {
                proposedTask = proposed
                banner = nil
            } else if let answer = turn.answerText, !answer.isEmpty {
                messages.append(Message(id: "turn-\(turn.turnId)", conversationId: turn.conversationId,
                                        role: .assistant, content: answer, createdAt: Date(),
                                        provider: turn.provider))
                banner = nil
            } else {
                banner = "The assistant returned no answer."   // contract says one of the two is set
            }
        } catch let e as APIError {
            banner = e.userMessage            // tell the truth; the user message stays, no fake reply
        } catch {
            banner = "Couldn't send. \(error.localizedDescription)"
        }
    }

    // MARK: - Proposed task (the human confirms before any task exists)

    /// `POST /v1/tasks` from the proposal with a fresh `client_request_id`. Success → banner with
    /// the short id and a Tasks refresh; failure keeps the card so the user can try again.
    func createProposedTask() async {
        guard let proposed = proposedTask, !creatingTask else { return }
        creatingTask = true; defer { creatingTask = false }
        let create = TaskCreate(from: proposed, workerId: workerForProject(proposed.projectId))
            .retrying(lastCreateAttempt)
        lastCreateAttempt = create
        do {
            let task = try await api.createTask(create)
            proposedTask = nil
            lastCreateAttempt = nil     // the same proposal later on is a new task
            banner = "Task created · \(task.id.prefix(8))"
            await onTaskCreated()
        } catch let e as APIError {
            banner = e.userMessage            // nothing durable happened; the card stays
        } catch {
            banner = "Couldn't create the task. \(error.localizedDescription)"
        }
    }

    func dismissProposedTask() { proposedTask = nil }

    // MARK: - Voice

    func startRecording() async {
        refreshVoiceMode()
        switch voiceMode {
        case .requestPermission:
            let granted = await AudioRecorder.requestPermission()
            voiceMode = VoiceFallbackPolicy.mode(permission: granted, voiceFeatureEnabled: voiceEnabled())
            if granted == .granted { beginRecording() }
        case .voiceAvailable:
            beginRecording()
        case .textOnlyFallback(let reason):
            banner = reason
        }
    }

    private func beginRecording() {
        do { try recorder.start() }
        catch { banner = "Microphone unavailable — type your request instead." }
    }

    /// Stops recording, uploads for transcription, and puts the transcript in the draft field so the
    /// user can review BEFORE sending (we never auto-submit a transcript).
    func stopAndTranscribe() async {
        guard let url = recorder.stop() else { return }
        await transcribe(url)
    }

    /// The cap ended the recording: same path as a manual stop. A nil URL means the recorder
    /// failed, which is reported rather than silently ignored.
    private func handleAutoStop(_ url: URL?) async {
        guard let url else { banner = "Recording stopped unexpectedly — try again or type."; return }
        await transcribe(url)
    }

    private func transcribe(_ url: URL) async {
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
