import SwiftUI

/// A simple live waveform + pulsing dot while recording. Non-colour cue (the word "Recording")
/// keeps it accessible; `accessibilityValue` reports elapsed seconds.
struct RecordingIndicator: View {
    let level: Float          // 0...1
    let elapsed: TimeInterval
    @State private var pulse = false

    var body: some View {
        HStack(spacing: 10) {
            Circle()
                .fill(.red)
                .frame(width: 12, height: 12)
                .scaleEffect(pulse ? 1.3 : 0.8)
                .animation(.easeInOut(duration: 0.6).repeatForever(autoreverses: true), value: pulse)
                .onAppear { pulse = true }

            // Lightweight bar meter.
            HStack(spacing: 2) {
                ForEach(0..<12, id: \.self) { i in
                    Capsule()
                        .fill(.red.opacity(0.8))
                        .frame(width: 3, height: barHeight(i))
                }
            }
            .frame(height: 24)

            Text(timeString).font(.caption.monospacedDigit()).foregroundStyle(.secondary)
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Recording")
        .accessibilityValue("\(Int(elapsed)) seconds")
    }

    private func barHeight(_ i: Int) -> CGFloat {
        let base = CGFloat(level) * 24
        let jitter = CGFloat((i % 3) + 1) * 2
        return max(3, min(24, base + jitter))
    }
    private var timeString: String {
        String(format: "%02d:%02d", Int(elapsed) / 60, Int(elapsed) % 60)
    }
}
