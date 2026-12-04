import SwiftUI
import AssistantKit

/// Watch root. Small-screen tabs: Talk (push-to-talk), Tasks, Approvals.
struct WatchRootView: View {
    @EnvironmentObject private var model: WatchModel

    var body: some View {
        switch model.authState {
        case .loading:
            ProgressView().accessibilityLabel("Loading")
        case .unpaired:
            WatchPairingView()
        case .paired:
            // watchOS TabView is vertically paged by default; swipe between the three screens.
            TabView {
                WatchMicView(vm: model.mic)
                WatchTasksView()
                WatchApprovalsView()
            }
        }
    }
}

/// Watch pairing. The independent watch signs in on-device (RESEARCH_FACTS): set the backend URL
/// (validated, applied immediately), then enter the code minted on a paired iPhone (Connections →
/// Pair another device) or by the backend CLI (`python -m app.cli pair-code`).
struct WatchPairingView: View {
    @EnvironmentObject private var model: WatchModel
    @State private var urlText = ""
    @State private var code = ""
    @State private var busy = false
    @State private var error: String?

    var body: some View {
        ScrollView {
            VStack(spacing: 10) {
                Image(systemName: "applewatch.radiowaves.left.and.right").font(.title2)
                Text("Pair this Watch").font(.headline)

                Text("Backend URL").font(.caption2).foregroundStyle(.secondary)
                TextField("https://host", text: $urlText)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                    .font(.caption)

                Text("Pairing code").font(.caption2).foregroundStyle(.secondary)
                TextField("xxxx-xxxx-xxxx", text: $code)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()

                if let error { Text(error).font(.caption2).foregroundStyle(.red).multilineTextAlignment(.center) }

                Button(busy ? "Pairing…" : "Pair") { Task { await pair() } }
                    .disabled(busy || PairingCode.normalize(code).isEmpty
                              || urlText.trimmingCharacters(in: .whitespaces).isEmpty)

                Text("Get the code from your paired iPhone (Connections → Pair another device) or run `python -m app.cli pair-code` on the backend. Codes expire quickly.")
                    .font(.caption2).foregroundStyle(.secondary).multilineTextAlignment(.center)
            }
            .padding()
        }
        .onAppear { if urlText.isEmpty { urlText = model.config.baseURL.absoluteString } }
        // If the phone's snapshot supplies a URL before the user typed one, reflect it.
        .onChange(of: model.config.baseURL) { _, newValue in
            if urlText.isEmpty || urlText == "http://localhost:8077" { urlText = newValue.absoluteString }
        }
    }

    private func pair() async {
        error = nil
        let url: URL
        do { url = try AppConfig.validatedBackendURL(urlText) }
        catch let e as BackendURLValidationError { error = e.userMessage; return }
        catch let err { error = err.localizedDescription; return }
        busy = true; defer { busy = false }
        await model.setBackendURL(url)
        do {
            // XCODE/VERIFY: generate a real device keypair; send the public key. Stub below.
            let pub = Data((0..<32).map { _ in UInt8.random(in: 0...255) }).base64EncodedString()
            let req = PairFinishRequest(pairingCode: PairingCode.normalize(code),
                                        deviceType: .watch, publicKey: pub, deviceName: "Apple Watch")
            _ = try await model.session.completePairing(req)
            model.authState = .paired
            await model.refresh()
        } catch let e as APIError {
            switch e {
            case .notFound, .conflict, .validation:
                error = "\(e.userMessage) Code wrong, used or expired — mint a new one on the iPhone or with `python -m app.cli pair-code`."
            default:
                error = e.userMessage
            }
        } catch let err { error = err.localizedDescription }
    }
}
