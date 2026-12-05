import XCTest
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif
@testable import AssistantKit

/// "Offline" is reserved for a device with no network path. An unreachable backend must say which
/// host:port could not be reached so the user can fix the URL (review finding 1.2).
final class TransportErrorMappingTests: XCTestCase {

    private func request(_ s: String) -> URLRequest { URLRequest(url: URL(string: s)!) }

    func testCannotConnectNamesHostAndExplicitPort() {
        let mapped = URLSessionTransport.mapURLError(URLError(.cannotConnectToHost),
                                                     request: request("https://pc.tailnet.ts.net:8443/v1/me"))
        XCTAssertEqual(mapped, .transport("Can't reach pc.tailnet.ts.net:8443"))
        XCTAssertTrue(mapped.userMessage.contains("pc.tailnet.ts.net:8443"))
    }

    func testTimedOutUsesDefaultPortForScheme() {
        let https = URLSessionTransport.mapURLError(URLError(.timedOut), request: request("https://pc.example/v1/tasks"))
        XCTAssertEqual(https, .transport("Can't reach pc.example:443"))
        let http = URLSessionTransport.mapURLError(URLError(.timedOut), request: request("http://localhost/health"))
        XCTAssertEqual(http, .transport("Can't reach localhost:80"))
    }

    func testNoNetworkPathIsOffline() {
        for code in [URLError.notConnectedToInternet, .networkConnectionLost, .dataNotAllowed] {
            XCTAssertEqual(URLSessionTransport.mapURLError(URLError(code), request: request("https://pc.example/")),
                           .offline, "\(code) must stay .offline (WATCH-02 no-false-submission path)")
        }
    }

    func testCancelledAndOtherErrors() {
        XCTAssertEqual(URLSessionTransport.mapURLError(URLError(.cancelled), request: request("https://pc.example/")), .cancelled)
        if case .transport = URLSessionTransport.mapURLError(URLError(.badServerResponse), request: request("https://pc.example/")) {
            // ok
        } else {
            XCTFail("unexpected mapping for .badServerResponse")
        }
    }
}
