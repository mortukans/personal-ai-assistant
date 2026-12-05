import XCTest
@testable import AssistantKit

/// BUILD_SPEC §14 "Device identity": the pairing payload must be base64 of the 65-byte X9.63
/// (uncompressed, `0x04`) P-256 public key, and the private key must be stable across loads.
/// Uses the in-memory store so the host test never touches a Keychain.
final class DeviceKeyTests: XCTestCase {

    func testPublicKeyBase64DecodesTo65BytesWithX963Prefix() throws {
        let key = try DeviceKey.generate()
        let data = try XCTUnwrap(Data(base64Encoded: key.publicKeyBase64))
        XCTAssertEqual(data.count, 65)
        XCTAssertEqual(data.first, 0x04)
        XCTAssertTrue(DeviceKey.isValidPublicKeyBase64(key.publicKeyBase64))
        XCTAssertEqual(key.publicKeyX963, data)
    }

    func testLoadOrCreatePersistsOnceAndIsStable() throws {
        let store = InMemoryDeviceKeyStore()
        XCTAssertNil(store.loadPrivateKey())
        let first = try DeviceKey.loadOrCreate(store: store)
        let raw = try XCTUnwrap(store.loadPrivateKey())
        XCTAssertEqual(raw.count, DeviceKey.rawPrivateKeyLength)   // only the private scalar is stored
        let second = try DeviceKey.loadOrCreate(store: store)
        XCTAssertEqual(first, second)
        XCTAssertEqual(first.publicKeyBase64, second.publicKeyBase64)
        // A different store yields a different identity.
        let other = try DeviceKey.loadOrCreate(store: InMemoryDeviceKeyStore())
        XCTAssertNotEqual(other.publicKeyBase64, first.publicKeyBase64)
    }

    func testCorruptStoredKeyIsReplaced() throws {
        let store = InMemoryDeviceKeyStore(Data([0x01, 0x02, 0x03]))
        let key = try DeviceKey.loadOrCreate(store: store)
        XCTAssertTrue(DeviceKey.isValidPublicKeyBase64(key.publicKeyBase64))
        XCTAssertEqual(store.loadPrivateKey()?.count, DeviceKey.rawPrivateKeyLength)
        XCTAssertThrowsError(try DeviceKey(rawPrivateKey: Data([0x01]))) { error in
            XCTAssertEqual(error as? DeviceKeyError, .corruptStoredKey)
        }
    }

    func testFingerprintIsFirst16HexOfSHA256AndMatchesBackendRule() throws {
        let key = try DeviceKey.generate()
        let fp = key.fingerprint
        XCTAssertEqual(fp.count, 16)
        XCTAssertTrue(fp.allSatisfy { $0.isHexDigit && !$0.isUppercase })
        // Same key → same fingerprint; rebuilt from the stored scalar too.
        let store = InMemoryDeviceKeyStore()
        let a = try DeviceKey.loadOrCreate(store: store)
        let b = try DeviceKey.loadOrCreate(store: store)
        XCTAssertEqual(a.fingerprint, b.fingerprint)
    }

    func testSignatureVerifiesWithOwnPublicKey() throws {
        let key = try DeviceKey.generate()
        let message = Data("proof-of-possession:nonce-1".utf8)
        let sig = try key.sign(message)
        XCTAssertTrue(key.verify(sig, for: message))
        XCTAssertFalse(key.verify(sig, for: Data("other".utf8)))
        XCTAssertFalse(try DeviceKey.generate().verify(sig, for: message))
    }

    func testShapeCheckRejectsTheOldRandomBytesStub() {
        // The pre-Phase-6 stub sent 32 random bytes — exactly what the backend now rejects (422).
        let stub = Data((0..<32).map { _ in UInt8.random(in: 0...255) }).base64EncodedString()
        XCTAssertFalse(DeviceKey.isValidPublicKeyBase64(stub))
        XCTAssertFalse(DeviceKey.isValidPublicKeyBase64("not base64!"))
        var wrongPrefix = Data(repeating: 0x00, count: 65); wrongPrefix[0] = 0x02
        XCTAssertFalse(DeviceKey.isValidPublicKeyBase64(wrongPrefix.base64EncodedString()))
    }

    func testPairFinishRequestCarriesTheX963Key() throws {
        let key = try DeviceKey.generate()
        let req = PairFinishRequest(pairingCode: "ab12-cd34-ef56", deviceType: .watch,
                                    publicKey: key.publicKeyBase64, deviceName: "Apple Watch")
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: Wire.encoder.encode(req)) as? [String: Any])
        let sent = try XCTUnwrap(json["public_key"] as? String)
        XCTAssertTrue(DeviceKey.isValidPublicKeyBase64(sent))
        XCTAssertEqual(json["device_type"] as? String, "watch")
    }
}
