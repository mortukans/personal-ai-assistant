import XCTest
@testable import AssistantKit

/// VOICE-01: mic-permission-denied (or unavailable) falls back to text entry — never a silent fail.
final class VoiceFallbackTests: XCTestCase {

    func testGrantedShowsVoice() {
        let mode = VoiceFallbackPolicy.mode(permission: .granted, voiceFeatureEnabled: true)
        XCTAssertEqual(mode, .voiceAvailable)
        XCTAssertTrue(VoiceFallbackPolicy.showsMicButton(mode))
    }

    func testUndeterminedRequestsPermission() {
        let mode = VoiceFallbackPolicy.mode(permission: .undetermined, voiceFeatureEnabled: true)
        XCTAssertEqual(mode, .requestPermission)
        XCTAssertTrue(VoiceFallbackPolicy.showsMicButton(mode))
    }

    func testDeniedFallsBackToTextWithReason() {
        let mode = VoiceFallbackPolicy.mode(permission: .denied, voiceFeatureEnabled: true)
        guard case .textOnlyFallback(let reason) = mode else { return XCTFail("expected fallback") }
        XCTAssertFalse(reason.isEmpty)
        XCTAssertFalse(VoiceFallbackPolicy.showsMicButton(mode))
    }

    func testFeatureDisabledFallsBack() {
        let mode = VoiceFallbackPolicy.mode(permission: .granted, voiceFeatureEnabled: false)
        guard case .textOnlyFallback = mode else { return XCTFail("expected fallback") }
    }

    func testNoMicHardwareFallsBack() {
        let mode = VoiceFallbackPolicy.mode(permission: .granted, voiceFeatureEnabled: true,
                                            microphoneHardwareAvailable: false)
        guard case .textOnlyFallback = mode else { return XCTFail("expected fallback") }
    }
}
