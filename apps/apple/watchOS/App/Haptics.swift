import Foundation
#if canImport(WatchKit)
import WatchKit
#endif

/// Wrist haptics for start/stop/success/failure/approval. Thin wrapper over `WKInterfaceDevice`.
enum Haptics {
    static func play(_ type: Kind) {
        #if canImport(WatchKit)
        WKInterfaceDevice.current().play(type.wk)
        #endif
    }

    enum Kind {
        case recordStart, recordStop, success, failure, approvalNeeded, notice
        #if canImport(WatchKit)
        var wk: WKHapticType {
            switch self {
            case .recordStart: return .start
            case .recordStop: return .stop
            case .success: return .success
            case .failure: return .failure
            case .approvalNeeded: return .notification
            case .notice: return .click
            }
        }
        #endif
    }
}
