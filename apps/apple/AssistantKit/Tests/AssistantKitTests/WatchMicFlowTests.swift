import XCTest
@testable import AssistantKit

/// The watch push-to-talk reducer (BUILD_SPEC §13): nothing is auto-submitted, the cap behaves like
/// a manual stop, answers and proposed tasks branch, Retry/Cancel go back to idle, and failures are
/// honest (WATCH-02).
final class WatchMicFlowTests: XCTestCase {

    private let proposed = ProposedTask(projectId: "p-1", projectName: "backend",
                                        instruction: "run tests", requestedCapabilities: [.readRepo, .runTests])

    private func run(_ events: [WatchMicEvent], from start: WatchMicPhase = .idle) -> WatchMicPhase {
        events.reduce(start) { WatchMicFlow.reduce($0, $1) }
    }

    func testManualStopGoesToTranscribingThenConfirm() {
        XCTAssertEqual(run([.recordingStarted]), .recording)
        XCTAssertEqual(run([.recordingStarted, .stopRequested]), .transcribing)
        XCTAssertEqual(run([.recordingStarted, .stopRequested, .transcribed(" hi there ")]),
                       .confirmTranscript("hi there"))
    }

    func testAutoStopAtCapContinuesToTranscribing() {
        XCTAssertEqual(run([.recordingStarted, .autoStopped(hasClip: true)]), .transcribing)
        // An unusable clip is an honest error, not a silent return to idle.
        XCTAssertEqual(run([.recordingStarted, .autoStopped(hasClip: false)]),
                       .error(WatchMicFlow.noClipMessage))
    }

    func testDuplicateStopAfterAutoStopIsIgnored() {
        let afterAuto = run([.recordingStarted, .autoStopped(hasClip: true)])
        XCTAssertEqual(WatchMicFlow.reduce(afterAuto, .stopRequested), .transcribing)
        XCTAssertEqual(WatchMicFlow.reduce(afterAuto, .autoStopped(hasClip: true)), .transcribing)
    }

    func testEmptyTranscriptIsAnError() {
        XCTAssertEqual(run([.recordingStarted, .stopRequested, .transcribed("   ")]),
                       .error(WatchMicFlow.emptyTranscriptMessage))
    }

    func testConfirmSendsAndRetryDiscards() {
        let confirm = WatchMicPhase.confirmTranscript("hi")
        XCTAssertEqual(WatchMicFlow.reduce(confirm, .confirm), .sending)
        XCTAssertEqual(WatchMicFlow.reduce(confirm, .retry), .idle)
        // The transcript cannot be sent twice or from the wrong phase.
        XCTAssertEqual(WatchMicFlow.reduce(.idle, .confirm), .idle)
        XCTAssertEqual(WatchMicFlow.reduce(.transcribing, .confirm), .transcribing)
    }

    func testAnswerVersusProposedTask() {
        XCTAssertEqual(WatchMicFlow.reduce(.sending, .turnAnswered("It is 3pm.")), .answer("It is 3pm."))
        XCTAssertEqual(WatchMicFlow.reduce(.sending, .turnAnswered("  ")), .error(WatchMicFlow.emptyReplyMessage))
        XCTAssertEqual(WatchMicFlow.reduce(.sending, .turnProposedTask(proposed)), .proposedTask(proposed))
        // A reply that arrives outside `sending` is stale and ignored.
        XCTAssertEqual(WatchMicFlow.reduce(.idle, .turnAnswered("x")), .idle)
    }

    func testRunCreatesTaskAndCancelReturnsToIdle() {
        let proposal = WatchMicPhase.proposedTask(proposed)
        XCTAssertEqual(WatchMicFlow.reduce(proposal, .run), .creatingTask)
        XCTAssertEqual(WatchMicFlow.reduce(proposal, .cancelProposal), .idle)
        XCTAssertEqual(WatchMicFlow.reduce(.creatingTask, .taskCreated("0123456789abcdef")),
                       .taskCreated("01234567"))
        // `run` is only honoured while a proposal is on screen.
        XCTAssertEqual(WatchMicFlow.reduce(.answer("a"), .run), .answer("a"))
    }

    func testFailuresAreHonestFromAnyInFlightPhase() {
        for phase in [WatchMicPhase.transcribing, .sending, .creatingTask] {
            XCTAssertEqual(WatchMicFlow.reduce(phase, .failed(.offline)), .offline)
            XCTAssertEqual(WatchMicFlow.reduce(phase, .failed(.message("boom"))), .error("boom"))
        }
        XCTAssertEqual(WatchMicFlow.reduce(.recording, .recorderFailed("Mic unavailable")), .error("Mic unavailable"))
        XCTAssertEqual(WatchMicFlow.reduce(.idle, .permissionDenied), .denied)
    }

    func testRecordingOnlyStartsFromRestingPhases() {
        for phase in [WatchMicPhase.idle, .answer("a"), .taskCreated("01234567"), .offline, .error("e")] {
            XCTAssertEqual(WatchMicFlow.reduce(phase, .recordingStarted), .recording, "\(phase)")
        }
        for phase in [WatchMicPhase.transcribing, .confirmTranscript("t"), .sending,
                      .proposedTask(proposed), .creatingTask, .denied] {
            XCTAssertEqual(WatchMicFlow.reduce(phase, .recordingStarted), phase, "\(phase)")
        }
    }

    func testResetAlwaysReturnsToIdle() {
        for phase in [WatchMicPhase.recording, .confirmTranscript("t"), .answer("a"),
                      .proposedTask(proposed), .taskCreated("x"), .offline, .denied, .error("e")] {
            XCTAssertEqual(WatchMicFlow.reduce(phase, .reset), .idle)
        }
    }
}
