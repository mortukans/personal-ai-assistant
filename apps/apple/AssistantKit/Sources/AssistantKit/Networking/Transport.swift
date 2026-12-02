import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

public enum HTTPMethod: String, Sendable {
    case GET, POST, DELETE, PUT, PATCH
}

/// Thin seam over URLSession so request building and the 401-refresh flow are unit-testable
/// without a live server (APIClientTests inject a stub transport).
public protocol Transport: Sendable {
    func send(_ request: URLRequest) async throws -> (Data, HTTPURLResponse)
}

public struct URLSessionTransport: Transport {
    private let session: URLSession
    public init(session: URLSession = .shared) { self.session = session }

    public func send(_ request: URLRequest) async throws -> (Data, HTTPURLResponse) {
        do {
            let (data, response) = try await session.data(for: request)
            guard let http = response as? HTTPURLResponse else {
                throw APIError.transport("Non-HTTP response")
            }
            return (data, http)
        } catch let error as URLError {
            switch error.code {
            case .notConnectedToInternet, .networkConnectionLost, .dataNotAllowed,
                 .internationalRoamingOff, .cannotConnectToHost, .timedOut:
                // WATCH-02 / offline: surface as a distinct, non-destructive error. The caller
                // must NOT treat this as a submission.
                throw APIError.offline
            case .cancelled:
                throw APIError.cancelled
            default:
                throw APIError.transport(error.localizedDescription)
            }
        }
    }
}
