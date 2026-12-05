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
            throw Self.mapURLError(error, request: request)
        }
    }

    /// Pure mapping from URLError → APIError (unit-tested). `.offline` is reserved for "this device
    /// has no network path"; a reachable network but an unreachable backend is a `.transport` error
    /// that names the host:port so the user can fix the URL (review finding 1.2).
    static func mapURLError(_ error: URLError, request: URLRequest) -> APIError {
        switch error.code {
        case .notConnectedToInternet, .networkConnectionLost, .dataNotAllowed, .internationalRoamingOff:
            // WATCH-02 / offline: surface as a distinct, non-destructive error. The caller
            // must NOT treat this as a submission.
            return .offline
        case .cannotConnectToHost, .timedOut:
            return .transport(unreachableMessage(for: request.url))
        case .cancelled:
            return .cancelled
        default:
            return .transport(error.localizedDescription)
        }
    }

    static func unreachableMessage(for url: URL?) -> String {
        guard let url, let host = url.host(), !host.isEmpty else { return "Can't reach the backend" }
        let port = url.port ?? (url.scheme?.lowercased() == "https" ? 443 : 80)
        return "Can't reach \(host):\(port)"
    }
}
