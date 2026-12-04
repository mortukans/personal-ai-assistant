import SwiftUI
import UIKit
import AssistantKit

/// Onboarding + device pairing. Step 1 sets the backend URL (validated; applied immediately so no
/// relaunch is needed). Step 2 enters the short-lived pairing code minted by an already-paired
/// phone ("Pair another device") or by the backend operator CLI (`python -m app.cli pair-code`).
/// The device public key is exchanged for a token pair; private keys never leave the device.
struct OnboardingView: View {
    @EnvironmentObject private var model: AppModel
    @State private var step: Step = .intro
    @State private var urlText = ""
    @State private var code = ""
    @State private var deviceName = ""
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

                if step == .intro {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("Backend URL").font(.caption).foregroundStyle(.secondary)
                        TextField("https://my-pc.tailnet.ts.net", text: $urlText)
                            .textFieldStyle(.roundedBorder)
                            .textInputAutocapitalization(.never)
                            .autocorrectionDisabled()
                            .keyboardType(.URL)
                            .textContentType(.URL)
                        Text("Use https:// (e.g. via Tailscale `tailscale serve`); http:// only for localhost.")
                            .font(.caption2).foregroundStyle(.tertiary)
                    }
                    .padding(.horizontal)
                }

                if step == .enterCode {
                    VStack(spacing: 12) {
                        TextField("Pairing code (xxxx-xxxx-xxxx)", text: $code)
                            .textFieldStyle(.roundedBorder).multilineTextAlignment(.center)
                            .font(.title3.monospaced())
                            .textInputAutocapitalization(.never)
                            .autocorrectionDisabled()
                        TextField("Device name (e.g. My iPhone)", text: $deviceName)
                            .textFieldStyle(.roundedBorder)
                        Text("Server: \(model.config.baseURL.absoluteString)")
                            .font(.caption).foregroundStyle(.secondary)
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
                    Text(step == .intro ? "Continue" : "Pair this iPhone")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
                .disabled(busy
                          || (step == .intro && urlText.trimmingCharacters(in: .whitespaces).isEmpty)
                          || (step == .enterCode && PairingCode.normalize(code).isEmpty))
                .padding(.horizontal)

                if step == .enterCode {
                    Text("Get a code from an already-paired iPhone (Connections → Pair another device) or, for the first device, run `python -m app.cli pair-code` on the backend host. Codes are case-insensitive and expire quickly.")
                        .font(.caption2).foregroundStyle(.tertiary).multilineTextAlignment(.center).padding(.horizontal)
                    Button("Change server") { error = nil; step = .intro }
                        .font(.caption)
                }
            }
            .padding(.bottom, 24)
            .navigationBarHidden(true)
            .onAppear { if urlText.isEmpty { urlText = model.config.baseURL.absoluteString } }
        }
    }

    private func primaryAction() async {
        error = nil
        switch step {
        case .intro:
            let url: URL
            do { url = try AppConfig.validatedBackendURL(urlText) }
            catch let e as BackendURLValidationError { error = e.userMessage; return }
            catch let err { error = err.localizedDescription; return }
            busy = true; defer { busy = false }
            await model.setBackendURL(url)
            // Reachability check: show the real reason (e.g. "Can't reach host:port") but still
            // let the user proceed — the code entry is where pairing is actually attempted.
            do {
                _ = try await model.session.api.health()
            } catch let e as APIError {
                error = "Couldn't reach the backend: \(e.userMessage) Check the URL, or continue if the server is starting."
            } catch let err {
                error = "Couldn't reach the backend: \(err.localizedDescription)"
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
            let req = PairFinishRequest(pairingCode: PairingCode.normalize(code),
                                        deviceType: .iphone,
                                        publicKey: publicKey,
                                        deviceName: deviceName.isEmpty ? UIDevice.current.name : deviceName)
            _ = try await model.session.completePairing(req)
            await model.didPair()
        } catch let e as APIError {
            switch e {
            case .notFound, .conflict, .validation:
                error = "\(e.userMessage) The code may be mistyped, used already, or expired — mint a new one from a paired iPhone (Connections → Pair another device) or `python -m app.cli pair-code`."
            default:
                error = e.userMessage
            }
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
