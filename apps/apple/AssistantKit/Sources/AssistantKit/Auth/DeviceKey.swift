import Foundation
#if canImport(CryptoKit)
import CryptoKit
#endif
#if canImport(Security)
import Security
#endif

/// Where the device's private key bytes live. The apps use the Keychain; tests inject memory.
public protocol DeviceKeyStore: Sendable {
    /// The raw 32-byte P-256 private scalar, or nil when no key has been created yet.
    func loadPrivateKey() -> Data?
    func savePrivateKey(_ raw: Data) throws
    func clear() throws
}

/// The device identity keypair (BUILD_SPEC §14 "Device identity").
///
/// - A real CryptoKit P-256 signing key, generated on first use.
/// - Only the private key's raw representation is persisted (Keychain, this device only, never
///   synced). The public key is derived from it on load, so nothing but the private scalar is stored.
/// - `publicKeyBase64` is what pairing sends: base64 of the 65-byte X9.63 (uncompressed, `0x04`)
///   public key, which the backend validates at `pair/finish` (422 otherwise) and fingerprints.
///
/// The backend does not verify signatures yet; `sign(_:)` is the hook for future proof-of-possession.
/// The struct holds only `Data`, so it is `Sendable` without relying on CryptoKit's own annotations.
public struct DeviceKey: Sendable, Equatable {
    /// Uncompressed X9.63 public key: 65 bytes, first byte `0x04`.
    public let publicKeyX963: Data
    private let privateKeyRaw: Data

    public static let x963Length = 65
    public static let x963Prefix: UInt8 = 0x04
    public static let rawPrivateKeyLength = 32

    public var publicKeyBase64: String { publicKeyX963.base64EncodedString() }

    /// First 16 hex characters of SHA-256 over the X9.63 bytes — the same value the backend exposes
    /// as `DeviceOut.public_key_fingerprint`, so Settings can show it for comparison.
    public var fingerprint: String {
        #if canImport(CryptoKit)
        let digest = SHA256.hash(data: publicKeyX963)
        return String(digest.map { String(format: "%02x", $0) }.joined().prefix(16))
        #else
        return ""
        #endif
    }

    // MARK: - Creation

    /// Rebuilds the keypair from a stored raw private key (32 bytes).
    public init(rawPrivateKey: Data) throws {
        #if canImport(CryptoKit)
        let key: P256.Signing.PrivateKey
        do { key = try P256.Signing.PrivateKey(rawRepresentation: rawPrivateKey) }
        catch { throw DeviceKeyError.corruptStoredKey }
        self.privateKeyRaw = key.rawRepresentation
        self.publicKeyX963 = key.publicKey.x963Representation
        #else
        throw DeviceKeyError.unavailable
        #endif
    }

    /// A brand-new random keypair (not persisted).
    public static func generate() throws -> DeviceKey {
        #if canImport(CryptoKit)
        return try DeviceKey(rawPrivateKey: P256.Signing.PrivateKey().rawRepresentation)
        #else
        throw DeviceKeyError.unavailable
        #endif
    }

    /// Loads the device key from `store`, creating and persisting one on first use. A stored blob
    /// that no longer parses is replaced (the device simply gets a new identity; it must pair again).
    public static func loadOrCreate(store: DeviceKeyStore) throws -> DeviceKey {
        if let raw = store.loadPrivateKey(), let existing = try? DeviceKey(rawPrivateKey: raw) {
            return existing
        }
        let fresh = try generate()
        try store.savePrivateKey(fresh.privateKeyRaw)
        return fresh
    }

    // MARK: - Signing (future proof-of-possession; unused by the backend today)

    /// ECDSA P-256 signature over `message`, DER-encoded.
    public func sign(_ message: Data) throws -> Data {
        #if canImport(CryptoKit)
        let key = try P256.Signing.PrivateKey(rawRepresentation: privateKeyRaw)
        return try key.signature(for: message).derRepresentation
        #else
        throw DeviceKeyError.unavailable
        #endif
    }

    /// Verifies a DER signature against this device's public key (used by the host tests).
    public func verify(_ derSignature: Data, for message: Data) -> Bool {
        #if canImport(CryptoKit)
        guard let pub = try? P256.Signing.PublicKey(x963Representation: publicKeyX963),
              let sig = try? P256.Signing.ECDSASignature(derRepresentation: derSignature) else { return false }
        return pub.isValidSignature(sig, for: message)
        #else
        return false
        #endif
    }

    // MARK: - Shape check (mirrors the backend's 422 rule)

    /// True when `base64` decodes to exactly 65 bytes starting with `0x04`.
    public static func isValidPublicKeyBase64(_ base64: String) -> Bool {
        guard let data = Data(base64Encoded: base64) else { return false }
        return data.count == x963Length && data.first == x963Prefix
    }
}

public enum DeviceKeyError: Error, Sendable, Equatable {
    case unavailable
    case corruptStoredKey
    case keychain(OSStatus)
}

// MARK: - Stores

/// Keychain-backed private-key storage. One generic-password item under `service`
/// (`lv.assistant.device-key` in both apps), `kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly`,
/// never marked synchronizable, so the key cannot leave this device or reach iCloud Keychain.
public final class KeychainDeviceKeyStore: DeviceKeyStore, @unchecked Sendable {
    public static let defaultService = "lv.assistant.device-key"

    private let service: String
    private let account: String
    private let lock = NSLock()

    public init(service: String = KeychainDeviceKeyStore.defaultService, account: String = "p256-signing-v1") {
        self.service = service
        self.account = account
    }

    public func loadPrivateKey() -> Data? {
        lock.lock(); defer { lock.unlock() }
        #if canImport(Security)
        var query = baseQuery()
        query[kSecReturnData as String] = true
        query[kSecMatchLimit as String] = kSecMatchLimitOne
        var item: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &item)
        guard status == errSecSuccess, let data = item as? Data else { return nil }
        return data
        #else
        return nil
        #endif
    }

    public func savePrivateKey(_ raw: Data) throws {
        lock.lock(); defer { lock.unlock() }
        #if canImport(Security)
        var query = baseQuery()
        SecItemDelete(query as CFDictionary)   // upsert keeps the accessibility attribute correct
        query[kSecValueData as String] = raw
        query[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        let status = SecItemAdd(query as CFDictionary, nil)
        guard status == errSecSuccess else { throw DeviceKeyError.keychain(status) }
        #else
        throw DeviceKeyError.unavailable
        #endif
    }

    public func clear() throws {
        lock.lock(); defer { lock.unlock() }
        #if canImport(Security)
        let status = SecItemDelete(baseQuery() as CFDictionary)
        guard status == errSecSuccess || status == errSecItemNotFound else {
            throw DeviceKeyError.keychain(status)
        }
        #endif
    }

    #if canImport(Security)
    private func baseQuery() -> [String: Any] {
        [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
            // Explicitly local-only: never ask iCloud Keychain to carry the private key.
            kSecAttrSynchronizable as String: false
        ]
    }
    #endif
}

/// In-memory store for tests and previews. Not persisted.
public final class InMemoryDeviceKeyStore: DeviceKeyStore, @unchecked Sendable {
    private let lock = NSLock()
    private var raw: Data?
    public init(_ initial: Data? = nil) { self.raw = initial }
    public func loadPrivateKey() -> Data? { lock.lock(); defer { lock.unlock() }; return raw }
    public func savePrivateKey(_ raw: Data) throws { lock.lock(); defer { lock.unlock() }; self.raw = raw }
    public func clear() throws { lock.lock(); defer { lock.unlock() }; raw = nil }
}
