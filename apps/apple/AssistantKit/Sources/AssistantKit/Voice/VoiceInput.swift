import Foundation

/// Microphone authorization, abstracted so the fallback decision (VOICE-01) is testable without
/// a device. Mirrors AVFoundation's `AVAudioApplication.recordPermission` cases.
public enum MicPermission: String, Sendable, Equatable {
    case undetermined
    case granted
    case denied
}

/// How the UI should present voice entry. Pure function of permission + capability so it can be
/// unit-tested (VOICE-01: mic-permission-denied falls back to text, never silently fails).
public enum VoiceInputMode: Sendable, Equatable {
    case voiceAvailable               // show the mic button
    case requestPermission            // first use: prompt, then re-evaluate
    case textOnlyFallback(reason: String)  // mic denied or unavailable → text entry only, with copy
}

public enum VoiceFallbackPolicy {
    /// Decide the input mode. `voiceFeatureEnabled` reflects AppConfig + server availability.
    public static func mode(permission: MicPermission,
                            voiceFeatureEnabled: Bool,
                            microphoneHardwareAvailable: Bool = true) -> VoiceInputMode {
        guard voiceFeatureEnabled else {
            return .textOnlyFallback(reason: "Voice is turned off in Settings.")
        }
        guard microphoneHardwareAvailable else {
            return .textOnlyFallback(reason: "No microphone is available. Type your request instead.")
        }
        switch permission {
        case .granted: return .voiceAvailable
        case .undetermined: return .requestPermission
        case .denied:
            return .textOnlyFallback(
                reason: "Microphone access is off. Enable it in Settings to use voice, or type your request.")
        }
    }

    /// Whether the mic button should be shown at all.
    public static func showsMicButton(_ mode: VoiceInputMode) -> Bool {
        switch mode {
        case .voiceAvailable, .requestPermission: return true
        case .textOnlyFallback: return false
        }
    }
}
