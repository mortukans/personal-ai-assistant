import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// Server-Sent-Events reader for `GET /v1/tasks/{id}/events` with `Accept: text/event-stream`.
///
/// This is the live stream used on iOS while a task detail screen is open. The reconnection
/// cursor is the last `sequence` seen; on drop, callers resume with `?after=<seq>` so no events
/// are lost or duplicated (BUILD_SPEC §4). On watchOS prefer polling (`APIClient.events`): watchOS
/// is foreground-first and long-lived streams are discouraged (RESEARCH_FACTS background limits).
public struct SSEClient: Sendable {
    private let baseURL: URL
    private let tokens: TokenProvider
    private let session: URLSession

    public init(config: AppConfig, tokens: TokenProvider, session: URLSession = .shared) {
        self.baseURL = config.baseURL
        self.tokens = tokens
        self.session = session
    }

    /// Streams decoded `Event`s. The stream ends when the server closes it or the Task is cancelled.
    /// Errors are delivered by the stream terminating; the caller resumes from its own cursor.
    public func stream(taskId: String, after sequence: Int) -> AsyncThrowingStream<Event, Error> {
        // Capture Sendable values locally so the stream closure never touches isolated state.
        let base = baseURL
        let tokenProvider = tokens
        let urlSession = session
        return AsyncThrowingStream { continuation in
            let work = Task {
                do {
                    var comps = URLComponents(url: base.appendingPathComponent("v1/tasks/\(taskId)/events"),
                                              resolvingAgainstBaseURL: false)!
                    comps.queryItems = [URLQueryItem(name: "after", value: String(sequence))]
                    var req = URLRequest(url: comps.url!)
                    req.httpMethod = "GET"
                    req.setValue("text/event-stream", forHTTPHeaderField: "Accept")
                    let token = try await tokenProvider.accessToken()
                    req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")

                    let (bytes, response) = try await urlSession.bytes(for: req)
                    if let http = response as? HTTPURLResponse, http.statusCode == 401 {
                        throw APIError.unauthorized
                    }

                    var dataBuffer = ""
                    for try await line in bytes.lines {
                        if Task.isCancelled { break }
                        if line.isEmpty {
                            // Dispatch on blank line (end of one SSE event).
                            if let event = Self.decodeEvent(from: dataBuffer) {
                                continuation.yield(event)
                            }
                            dataBuffer = ""
                        } else if line.hasPrefix("data:") {
                            let payload = line.dropFirst(5).trimmingCharacters(in: .whitespaces)
                            dataBuffer += payload
                        }
                        // `event:` and `id:` lines are ignored; our payload carries its own type+sequence.
                    }
                    continuation.finish()
                } catch is CancellationError {
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in work.cancel() }
        }
    }

    static func decodeEvent(from json: String) -> Event? {
        guard let data = json.data(using: .utf8), !data.isEmpty else { return nil }
        return try? Wire.decoder.decode(Event.self, from: data)
    }
}
