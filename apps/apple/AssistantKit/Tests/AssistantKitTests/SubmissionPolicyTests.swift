import XCTest
@testable import AssistantKit

/// WATCH-02 at the policy level: offline attempts never masquerade as a submission.
final class SubmissionPolicyTests: XCTestCase {

    func testCreatedIsConfirmed() {
        let o = SubmissionPolicy.outcome(forCreated: "t-9")
        XCTAssertEqual(o, .submitted(id: "t-9"))
        XCTAssertTrue(o.isConfirmedByServer)
    }

    func testOfflineWithoutQueueReportsFailedOffline() {
        let o = SubmissionPolicy.outcome(for: APIError.offline, clientRequestId: "r1", allowLocalQueue: false)
        XCTAssertEqual(o, .failedOffline)
        XCTAssertFalse(o.isConfirmedByServer)
        XCTAssertTrue(o.userMessage.lowercased().contains("offline"))
    }

    func testOfflineWithQueueHoldsLocally() {
        let o = SubmissionPolicy.outcome(for: APIError.offline, clientRequestId: "r1", allowLocalQueue: true)
        XCTAssertEqual(o, .queuedLocally(clientRequestId: "r1"))
        XCTAssertFalse(o.isConfirmedByServer)
    }

    func testTransportErrorIsNotASubmission() {
        let o = SubmissionPolicy.outcome(for: APIError.transport("boom"), clientRequestId: "r1")
        XCTAssertFalse(o.isConfirmedByServer)
    }

    func testValidationErrorSurfacesMessage() {
        let body = APIErrorBody(error: .init(code: "bad", message: "instruction required", requestId: "rq1"))
        let o = SubmissionPolicy.outcome(for: APIError.validation(body), clientRequestId: "r1")
        if case .failed(let m) = o { XCTAssertEqual(m, "instruction required") }
        else { XCTFail("expected .failed") }
    }
}
