import SwiftUI
import UIKit
import AssistantKit

/// Onboarding + device pairing. The phone pairs by entering/generating a short-lived code; the
/// device public key is exchanged for a token pair. Private keys never leave the device.
struct OnboardingView: View {
    @EnvironmentObject private var model: AppModel
    @State private var step: Step = .intro
    @State private var code = ""
    @State private var deviceName = ""
    @State private var expiresAt: Date?
    @State private var error: String?
    @State private var busy = false

    enum Step { case intro, enterCode }

    var body: some View {
        NavigationStack {
            VStack(spacing: 20) {
                Spacer()
                Image(systemName: "sparkles").font(.system(size: 60)).foregroundStyle(.tint)
                Text("Personal Assistant").font(.largeTitle.bold())
                Text("Pair this iPhone with your assistant backend to begin. Your tokens are stored only in this device's Keychain.")
                    .multilineTextAlignment(.center).foregroundStyle(.secondary).padding(.horizontal)

                if step == .enterCode {
                    VStack(spacing: 12) {
                        TextField("Pairing code", text: $code)
                            .textFieldStyle(.roundedBorder).multilineTextAlignment(.center)
                            .font(.title3.monospaced())
                            .textInputAutocapitalization(.characters)
                        TextField("Device name (e.g. My iPhone)", text: $deviceName)
                            .textFieldStyle(.roundedBorder)
                        if let expiresAt {
                            Text("Code expires \(expiresAt, format: .relative(presentation: .named))")
                                .font(.caption).foregroundStyle(.secondary)
                        }
                    }
                    .padding(.horizontal)
                }

                if let error {
                    Text(error).font(.caption).foregroundStyle(.red).multilineTextAlignment(.center).padding(.horizontal)
                }

                Spacer()

                Button {
                    Task { await primaryAction() }
                } label: {
                    Text(step == .intro ? "Start pairing" : "Pair this iPhone")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
                .disabled(busy || (step == .enterCode && code.trimmingCharacters(in: .whitespaces).isEmpty))
                .padding(.horizontal)

                if step == .enterCode {
                    Text("Scan the QR shown on your paired device or the backend console, or type the code.")
                        .font(.caption2).foregroundStyle(.tertiary).multilineTextAlignment(.center).padding(.horizontal)
                }
            }
            .padding(.bottom, 24)
            .navigationBarHidden(true)
        }
    }

    private func primaryAction() async {
        error = nil
        switch step {
        case .intro:
            // A brand-new device enters a code shown by an already-authenticated surface (owner path).
            // If this build is the owner device, startDevicePairing() mints a code to display.
            busy = true; defer { busy = false }
            if let start = try? await model.session.api.startDevicePairing() {
                code = start.pairingCode   // convenience when the same device is authorized
                expiresAt = start.expiresAt
            }
            deviceName = UIDevice.current.name
            step = .enterCode
        case .enterCode:
            await finishPairing()
        }
    }

    private func finishPairing() async {
        busy = true; defer { busy = false }
        do {
            // XCODE/VERIFY: generate a real device keypair (CryptoKit) and send the public key.
            // The private key stays in the Secure Enclave / Keychain. Placeholder below.
            let publicKey = DeviceKey.ensurePublicKeyBase64()
            let req = PairFinishRequest(pairingCode: code.trimmingCharacters(in: .whitespaces),
                                        deviceType: .iphone,
                                        publicKey: publicKey,
                                        deviceName: deviceName.isEmpty ? UIDevice.current.name : deviceName)
            _ = try await model.session.completePairing(req)
            await model.didPair()
        } catch let e as APIError {
            error = e.userMessage
        } catch let err {
            error = err.localizedDescription
        }
    }
}

/// Minimal device-key seam. VERIFY: replace with CryptoKit `SecureEnclave.P256.Signing.PrivateKey`
/// (fallback to `P256` where the enclave is unavailable), persisting only the private key reference
/// in the Keychain and sending the base64 public key. This stub returns a stable per-install key.
enum DeviceKey {
    static func ensurePublicKeyBase64() -> String {
        let defaults = UserDefaults.standard
        let key = "devicePublicKeyB64"
        if let existing = defaults.string(forKey: key) { return existing }
        let random = Data((0..<32).map { _ in UInt8.random(in: 0...255) }).base64EncodedString()
        defaults.set(random, forKey: key)
        return random
    }
}
