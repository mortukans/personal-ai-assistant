import Foundation

/// Runtime configuration shared by both apps. The backend base URL is CONFIGURABLE —
/// never hardcode a production host, never embed secrets (BUILD_SPEC §0/§8).
///
/// Resolution order:
///   1. A URL the user entered in Settings (persisted under `backendBaseURLOverride`).
///   2. The `ASSISTANT_BACKEND_URL` Info.plist value (set per build configuration).
///   3. The dev default `http://localhost:8077`.
public struct AppConfig: Sendable {
    public var baseURL: URL
    /// Default STT/TTS are server-side; the client only flags whether voice is enabled.
    public var voiceEnabled: Bool

    public init(baseURL: URL, voiceEnabled: Bool = true) {
        self.baseURL = baseURL
        self.voiceEnabled = voiceEnabled
    }

    public static let devDefault = AppConfig(baseURL: URL(string: "http://localhost:8077")!)

    /// Builds config from UserDefaults override → Info.plist → dev default.
    public static func resolve(
        defaults: UserDefaults = .standard,
        infoDictionary: [String: Any]? = Bundle.main.infoDictionary
    ) -> AppConfig {
        if let override = defaults.string(forKey: Keys.backendBaseURLOverride),
           let url = URL(string: override), url.scheme != nil {
            return AppConfig(baseURL: url)
        }
        if let plist = infoDictionary?["ASSISTANT_BACKEND_URL"] as? String,
           let url = URL(string: plist), url.scheme != nil {
            return AppConfig(baseURL: url)
        }
        return .devDefault
    }

    public enum Keys {
        public static let backendBaseURLOverride = "backendBaseURLOverride"
    }

    // MARK: - Backend URL entry (BUILD_SPEC §10: set + validate the URL BEFORE pairing)

    /// Validates user-entered text as a backend base URL: scheme must be http/https and a host is
    /// required. Whitespace and trailing slashes are stripped; query/fragment are rejected because
    /// the client appends paths to this base.
    public static func validatedBackendURL(_ raw: String) throws -> URL {
        var text = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { throw BackendURLValidationError.empty }
        while text.hasSuffix("/") { text.removeLast() }
        guard text.contains("://"), let comps = URLComponents(string: text) else {
            throw BackendURLValidationError.malformed
        }
        guard let scheme = comps.scheme?.lowercased(), scheme == "http" || scheme == "https" else {
            throw BackendURLValidationError.unsupportedScheme(comps.scheme ?? "")
        }
        guard let host = comps.host, !host.isEmpty else { throw BackendURLValidationError.missingHost }
        guard comps.query == nil, comps.fragment == nil else { throw BackendURLValidationError.malformed }
        var normalized = comps
        normalized.scheme = scheme
        guard let url = normalized.url else { throw BackendURLValidationError.malformed }
        return url
    }

    /// Persists the user's choice so `resolve()` picks it up on the next launch. Callers rebuild
    /// their live session immediately (`AppModel.setBackendURL` / `WatchModel.setBackendURL`).
    public static func saveBackendURLOverride(_ url: URL, defaults: UserDefaults = .standard) {
        defaults.set(url.absoluteString, forKey: Keys.backendBaseURLOverride)
    }

    /// Whether the user (or an adopted phone snapshot) has already chosen a URL on this device.
    public static func hasBackendURLOverride(defaults: UserDefaults = .standard) -> Bool {
        guard let s = defaults.string(forKey: Keys.backendBaseURLOverride) else { return false }
        return !s.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }
}

/// Why a typed backend URL was rejected, with copy the entry screens show inline.
public enum BackendURLValidationError: Error, Sendable, Equatable {
    case empty
    case malformed
    case unsupportedScheme(String)
    case missingHost

    public var userMessage: String {
        switch self {
        case .empty: return "Enter the backend URL, e.g. https://my-pc.tailnet.ts.net"
        case .malformed: return "That isn't a valid URL. Include the scheme, e.g. https://host:8077"
        case .unsupportedScheme(let s):
            return "Unsupported scheme \"\(s)\". Use https:// (or http:// for localhost only)."
        case .missingHost: return "The URL needs a host name, e.g. https://my-pc.tailnet.ts.net"
        }
    }
}

/// Shared JSON coders configured for the contract wire format: ISO-8601 with fractional
/// seconds tolerated, UTC `Z`. snake_case ↔ camelCase is handled explicitly per-model via
/// CodingKeys (NOT via `.convertFromSnakeCase`, so decoding stays predictable for nested keys).
public enum Wire {
    public nonisolated(unsafe) static let decoder: JSONDecoder = {
        let d = JSONDecoder()
        d.dateDecodingStrategy = .custom { decoder in
            let c = try decoder.singleValueContainer()
            let s = try c.decode(String.self)
            if let date = ISO8601.flexible.date(from: s) { return date }
            throw DecodingError.dataCorruptedError(in: c, debugDescription: "Bad ISO-8601 date: \(s)")
        }
        return d
    }()

    public nonisolated(unsafe) static let encoder: JSONEncoder = {
        let e = JSONEncoder()
        e.dateEncodingStrategy = .custom { date, encoder in
            var c = encoder.singleValueContainer()
            try c.encode(ISO8601.strict.string(from: date))
        }
        return e
    }()
}

/// ISO-8601 formatters. `flexible` accepts timestamps with or without fractional seconds
/// (the contract fixtures use `...Z` without fractions; servers may add them).
enum ISO8601 {
    nonisolated(unsafe) static let strict: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime]
        return f
    }()

    static func date(from s: String) -> Date? { flexible.date(from: s) }

    // ISO8601DateFormatter is a non-Sendable class, but these are configured once and only
    // read (parsing is thread-safe on the modern formatters), so the struct is safe to share.
    struct Flexible: @unchecked Sendable {
        private let withFraction: ISO8601DateFormatter = {
            let f = ISO8601DateFormatter()
            f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
            return f
        }()
        private let plain: ISO8601DateFormatter = {
            let f = ISO8601DateFormatter()
            f.formatOptions = [.withInternetDateTime]
            return f
        }()
        func date(from s: String) -> Date? {
            withFraction.date(from: s) ?? plain.date(from: s)
        }
    }
    static let flexible = Flexible()
}
