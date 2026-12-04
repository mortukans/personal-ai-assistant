import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif
@testable import AssistantKit

/// A scripted transport for deterministic client tests. Records every request it sees and returns
/// queued responses in order, so tests can assert request building AND drive the 401-refresh path.
final class StubTransport: Transport, @unchecked Sendable {
    struct Response { let status: Int; let body: Data }
    private let lock = NSLock()
    private(set) var requests: [URLRequest] = []
    private var queue: [Response]
    /// Optional per-path handler (takes precedence over the queue) for refresh endpoints etc.
    var handler: (@Sendable (URLRequest) -> Response?)?

    init(_ responses: [Response] = []) { self.queue = responses }

    func enqueue(status: Int, json: String) {
        lock.lock(); defer { lock.unlock() }
        queue.append(Response(status: status, body: Data(json.utf8)))
    }
    func enqueue(status: Int, data: Data = Data()) {
        lock.lock(); defer { lock.unlock() }
        queue.append(Response(status: status, body: data))
    }

    func send(_ request: URLRequest) async throws -> (Data, HTTPURLResponse) {
        // Scoped locking: manual lock()/unlock() is rejected in async contexts by Swift 6.2+.
        let response: Response = try lock.withLock {
            requests.append(request)
            if let scripted = handler?(request) { return scripted }
            if !queue.isEmpty { return queue.removeFirst() }
            throw APIError.transport("StubTransport: no response queued")
        }
        let http = HTTPURLResponse(url: request.url!, statusCode: response.status,
                                   httpVersion: "HTTP/1.1", headerFields: nil)!
        return (response.body, http)
    }

    var lastRequest: URLRequest? { lock.lock(); defer { lock.unlock() }; return requests.last }
    func authHeader(at index: Int) -> String? {
        lock.lock(); defer { lock.unlock() }
        guard requests.indices.contains(index) else { return nil }
        return requests[index].value(forHTTPHeaderField: "Authorization")
    }
}

/// A transport that always throws `.offline`, for the WATCH-02 no-false-submission test.
struct OfflineTransport: Transport {
    func send(_ request: URLRequest) async throws -> (Data, HTTPURLResponse) {
        throw APIError.offline
    }
}

enum Fixture {
    static func data(_ name: String) throws -> Data {
        let url = Bundle.module.url(forResource: "Fixtures/\(name)", withExtension: nil)
            ?? Bundle.module.url(forResource: name, withExtension: nil, subdirectory: "Fixtures")
        guard let url else { throw NSError(domain: "Fixture", code: 1, userInfo: [NSLocalizedDescriptionKey: "missing \(name)"]) }
        return try Data(contentsOf: url)
    }
}
