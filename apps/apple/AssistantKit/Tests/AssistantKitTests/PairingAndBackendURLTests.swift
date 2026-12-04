import XCTest
@testable import AssistantKit

/// Phase 1 "reach it and pair it": the backend URL must be validated (scheme + host) before pairing,
/// and pairing codes are case-insensitive (lowercased + trimmed before sending; BUILD_SPEC §10).
final class PairingAndBackendURLTests: XCTestCase {

    func testValidHTTPSURLWithPortIsAccepted() throws {
        let url = try AppConfig.validatedBackendURL(" https://my-pc.tailnet.ts.net:8443 ")
        XCTAssertEqual(url.absoluteString, "https://my-pc.tailnet.ts.net:8443")
        XCTAssertEqual(url.scheme, "https")
        XCTAssertEqual(url.port, 8443)
    }

    func testTrailingSlashAndSchemeCaseAreNormalized() throws {
        let url = try AppConfig.validatedBackendURL("HTTP://localhost:8077/")
        XCTAssertEqual(url.absoluteString, "http://localhost:8077")
    }

    func testPathPrefixIsKept() throws {
        let url = try AppConfig.validatedBackendURL("https://gw.example.com/assistant/")
        XCTAssertEqual(url.absoluteString, "https://gw.example.com/assistant")
    }

    func testMissingSchemeIsRejected() {
        XCTAssertThrowsError(try AppConfig.validatedBackendURL("localhost:8077")) { error in
            XCTAssertEqual(error as? BackendURLValidationError, .malformed)
        }
    }

    func testUnsupportedSchemeIsRejected() {
        XCTAssertThrowsError(try AppConfig.validatedBackendURL("ftp://host")) { error in
            XCTAssertEqual(error as? BackendURLValidationError, .unsupportedScheme("ftp"))
        }
    }

    func testMissingHostIsRejected() {
        // VERIFY: assumes URLComponents(string: "https://") parses with an empty host (it does on
        // current Foundation); if it returned nil the error would be .malformed — either is a rejection.
        XCTAssertThrowsError(try AppConfig.validatedBackendURL("https://")) { error in
            let e = error as? BackendURLValidationError
            XCTAssertTrue(e == .missingHost || e == .malformed, "got \(String(describing: e))")
        }
    }

    func testEmptyIsRejected() {
        XCTAssertThrowsError(try AppConfig.validatedBackendURL("   ")) { error in
            XCTAssertEqual(error as? BackendURLValidationError, .empty)
        }
        XCTAssertFalse(BackendURLValidationError.empty.userMessage.isEmpty)
    }

    func testQueryStringIsRejected() {
        XCTAssertThrowsError(try AppConfig.validatedBackendURL("https://host?x=1")) { error in
            XCTAssertEqual(error as? BackendURLValidationError, .malformed)
        }
    }

    func testOverridePersistsAndResolves() throws {
        let suite = "PairingAndBackendURLTests.\(UUID().uuidString)"
        let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }

        XCTAssertFalse(AppConfig.hasBackendURLOverride(defaults: defaults))
        let url = try AppConfig.validatedBackendURL("https://pc.tailnet.ts.net")
        AppConfig.saveBackendURLOverride(url, defaults: defaults)
        XCTAssertTrue(AppConfig.hasBackendURLOverride(defaults: defaults))
        // The persisted override wins over the Info.plist value and the dev default.
        let resolved = AppConfig.resolve(defaults: defaults, infoDictionary: ["ASSISTANT_BACKEND_URL": "http://localhost:8077"])
        XCTAssertEqual(resolved.baseURL, url)
    }

    func testPairingCodeIsTrimmedAndLowercased() {
        XCTAssertEqual(PairingCode.normalize("  AB12-CD34-EF56\n"), "ab12-cd34-ef56")
        XCTAssertEqual(PairingCode.normalize(""), "")
    }
}
