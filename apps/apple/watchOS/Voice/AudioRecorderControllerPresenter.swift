import Foundation
#if canImport(WatchKit)
import WatchKit
#endif

/// Alternative push-to-talk using the system recorder sheet
/// `presentAudioRecorderController(withOutputURL:preset:options:completion:)` (RESEARCH_FACTS). It
/// records to a file we then upload. We cap length with `WKAudioRecorderControllerOptionsMaximumDurationKey`.
///
/// VERIFY: this API lives on `WKInterfaceController`. In a pure SwiftUI watch app you must obtain a
/// controller instance (e.g. via a storyboard-hosted controller or a `WKHostingController`). If you
/// keep the SwiftUI-only design, prefer `WatchVoiceRecorder` (AVAudioRecorder). This presenter is
/// provided for teams that add a `WKInterfaceController` host.
enum AudioRecorderControllerPresenter {
    #if canImport(WatchKit)
    @MainActor
    static func present(from controller: WKInterfaceController,
                        maxDuration: TimeInterval = 15,
                        completion: @escaping (Result<URL, Error>) -> Void) {
        let url = FileManager.default.temporaryDirectory.appendingPathComponent("ptt-\(UUID().uuidString).m4a")
        let options: [AnyHashable: Any] = [
            WKAudioRecorderControllerOptionsMaximumDurationKey: maxDuration,
            WKAudioRecorderControllerOptionsActionTitleKey: "Send",
            WKAudioRecorderControllerOptionsAutorecordKey: true
        ]
        controller.presentAudioRecorderController(withOutputURL: url,
                                                  preset: .narrowBandSpeech,
                                                  options: options) { didSave, error in
            if let error { completion(.failure(error)) }
            else if didSave { completion(.success(url)) }
            else { completion(.failure(CocoaError(.userCancelled))) }
        }
    }
    #endif
}
