import Foundation
#if canImport(Security)
import Security
#endif

/// Abstraction so tests can inject an in-memory store and the apps use the Keychain.
public protocol TokenStore: Sendable {
    func load() -> TokenPair?
    func save(_ pair: TokenPair) throws
    func clear() throws
}

/// Keychain-backed token storage. Stores the whole `TokenPair` as one JSON blob under a single
/// account. Uses `kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly` so tokens survive reboots for
/// background refetch (APNs wake) but never leave the device or sync to iCloud. (BUILD_SPEC §0: no
/// secrets in clients beyond the OS keychain.)
///
/// On watchOS the Security framework is available; the watch stores its OWN device tokens because
/// the watch app is independent and authenticates directly (RESEARCH_FACTS: sign-in on the watch).
public final class KeychainTokenStore: TokenStore, @unchecked Sendable {
    private let service: String
    private let account: String
    private let accessGroup: String?
    private let lock = NSLock()

    /// - Parameters:
    ///   - service: keychain service, e.g. "com.example.assistant.tokens".
    ///   - account: which device role, e.g. "device-session".
    ///   - accessGroup: // XCODE: set to a shared keychain access group ONLY if you later want the
    ///     phone and watch to share a session. For the independent-watch design they are separate.
    public init(service: String, account: String = "device-session", accessGroup: String? = nil) {
        self.service = service
        self.account = account
        self.accessGroup = accessGroup
    }

    public func load() -> TokenPair? {
        lock.lock(); defer { lock.unlock() }
        #if canImport(Security)
        var query = baseQuery()
        query[kSecReturnData as String] = true
        query[kSecMatchLimit as String] = kSecMatchLimitOne
        var item: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &item)
        guard status == errSecSuccess, let data = item as? Data else { return nil }
        return try? Wire.decoder.decode(TokenPair.self, from: data)
        #else
        return nil
        #endif
    }

    public func save(_ pair: TokenPair) throws {
        lock.lock(); defer { lock.unlock() }
        #if canImport(Security)
        let data = try Wire.encoder.encode(pair)
        var query = baseQuery()
        // Upsert: delete then add keeps the accessibility attribute correct.
        SecItemDelete(query as CFDictionary)
        query[kSecValueData as String] = data
        query[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        let status = SecItemAdd(query as CFDictionary, nil)
        guard status == errSecSuccess else { throw KeychainError.osStatus(status) }
        #else
        throw KeychainError.unavailable
        #endif
    }

    public func clear() throws {
        lock.lock(); defer { lock.unlock() }
        #if canImport(Security)
        let status = SecItemDelete(baseQuery() as CFDictionary)
        guard status == errSecSuccess || status == errSecItemNotFound else {
            throw KeychainError.osStatus(status)
        }
        #endif
    }

    #if canImport(Security)
    private func baseQuery() -> [String: Any] {
        var q: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account
        ]
        if let accessGroup { q[kSecAttrAccessGroup as String] = accessGroup }
        return q
    }
    #endif

    public enum KeychainError: Error, Sendable { case osStatus(OSStatus); case unavailable }
}

/// In-memory store for tests/previews. Not persisted.
public final class InMemoryTokenStore: TokenStore, @unchecked Sendable {
    private let lock = NSLock()
    private var pair: TokenPair?
    public init(_ initial: TokenPair? = nil) { self.pair = initial }
    public func load() -> TokenPair? { lock.lock(); defer { lock.unlock() }; return pair }
    public func save(_ pair: TokenPair) throws { lock.lock(); defer { lock.unlock() }; self.pair = pair }
    public func clear() throws { lock.lock(); defer { lock.unlock() }; self.pair = nil }
}
