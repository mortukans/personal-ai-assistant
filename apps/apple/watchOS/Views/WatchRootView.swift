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

/// Minimal watch pairing. The independent watch signs in on-device (RESEARCH_FACTS). A full flow
/// would mirror the phone's code entry; here we show the entry point.
struct WatchPairingView: View {
    @EnvironmentObject private var model: WatchModel
    @State private var code = ""
    @State private var busy = false
    @State private var error: String?

    var body: some View {
        ScrollView {
            VStack(spacing: 10) {
                Image(systemName: "applewatch.radiowaves.left.and.right").font(.title2)
                Text("Pair this Watch").font(.headline)
                TextField("Code", text: $code)
                    .textFieldStyle(.roundedBorder)
                if let error { Text(error).font(.caption2).foregroundStyle(.red) }
                Button(busy ? "Pairing…" : "Pair") { Task { await pair() } }
                    .disabled(busy || code.isEmpty)
            }
            .padding()
        }
    }

    private func pair() async {
        busy = true; defer { busy = false }
        do {
            // XCODE/VERIFY: generate a real device keypair; send the public key. Stub below.
            let pub = Data((0..<32).map { _ in UInt8.random(in: 0...255) }).base64EncodedString()
            let req = PairFinishRequest(pairingCode: code.trimmingCharacters(in: .whitespaces),
                                        deviceType: .watch, publicKey: pub, deviceName: "Apple Watch")
            _ = try await model.session.completePairing(req)
            model.authState = .paired
            await model.refresh()
        } catch let e as APIError { error = e.userMessage }
        catch let err { error = err.localizedDescription }
    }
}
