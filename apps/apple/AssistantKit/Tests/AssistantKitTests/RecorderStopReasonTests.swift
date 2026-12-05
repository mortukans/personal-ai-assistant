import XCTest
@testable import AssistantKit

/// BUILD_SPEC §13 voice: a cap-triggered stop is handled like a manual stop (the clip continues to
/// transcription); the app-initiated stop is not reported twice.
final class RecorderStopReasonTests: XCTestCase {

    func testAppRequestedStopIsManualRegardlessOfFlag() {
        XCTAssertEqual(RecorderStopReason.classify(didFinishSuccessfully: true, stopRequestedByApp: true), .manual)
        XCTAssertEqual(RecorderStopReason.classify(didFinishSuccessfully: false, stopRequestedByApp: true), .manual)
        XCTAssertFalse(RecorderStopReason.manual.isAutoStop)
    }

    func testCapStopWithIntactClipIsCap() {
        let reason = RecorderStopReason.classify(didFinishSuccessfully: true, stopRequestedByApp: false)
        XCTAssertEqual(reason, .cap)
        XCTAssertTrue(reason.isAutoStop)   // the view-model must continue to transcription
    }

    func testUnsuccessfulFinishWithoutAppStopIsFailed() {
        let reason = RecorderStopReason.classify(didFinishSuccessfully: false, stopRequestedByApp: false)
        XCTAssertEqual(reason, .failed)
        XCTAssertTrue(reason.isAutoStop)   // still reported, with a nil URL, so the UI tells the truth
    }
}
