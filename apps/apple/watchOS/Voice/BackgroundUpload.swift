import Foundation

/// Background URLSession for audio uploads that may outlive the foreground (RESEARCH_FACTS: watch
/// networking that outlives foreground uses a background URLSession; completion is delivered via
/// WKURLSessionRefreshBackgroundTask).
///
/// VERIFY: the transcription RESPONSE for a background upload arrives via the session delegate's
/// `didReceive data` / `didCompleteWithError`, not inline. For the simple push-to-talk flow the VM
/// uploads in the foreground and awaits the transcript; this type exists so an upload started just
/// before backgrounding still completes, and the delegate reattaches to it.
final class BackgroundUpload: NSObject, @unchecked Sendable {
    static let identifier = "com.example.assistant.watch.upload"
    private static let shared = BackgroundUpload()
    private lazy var session: URLSession = {
        let config = URLSessionConfiguration.background(withIdentifier: Self.identifier)
        config.isDiscretionary = false
        config.sessionSendsLaunchEvents = true
        return URLSession(configuration: config, delegate: self, delegateQueue: nil)
    }()

    /// Re-materialize the background session so the system can deliver its pending delegate events
    /// after a relaunch. VERIFY: wire `urlSession(_:dataTask:didReceive:)` to parse and store the
    /// transcription result when you move uploads off the foreground path.
    static func reattach(sessionIdentifier: String) {
        guard sessionIdentifier == identifier else { return }
        _ = shared.session
    }
}

extension BackgroundUpload: URLSessionDataDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        // VERIFY: handle completion/retry here for background uploads.
    }
}
