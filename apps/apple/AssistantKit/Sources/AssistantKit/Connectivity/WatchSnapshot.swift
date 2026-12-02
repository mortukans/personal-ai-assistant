import Foundation

/// The latest-state snapshot pushed phone → watch via `updateApplicationContext`.
///
/// This is an OPPORTUNISTIC convenience only. The watch app is independent and fetches
/// authoritative state from the backend via URLSession; WatchConnectivity is never the data source
/// (RESEARCH_FACTS: "WCSession can't be its main data source"). The snapshot lets the watch show a
/// warm first screen when the phone is nearby, clearly labeled as possibly-stale.
public struct WatchSnapshot: Codable, Sendable, Hashable {
    public var generatedAt: Date
    public var pendingApprovalCount: Int
    public var recentTasks: [Item]
    public var workerOnline: Bool

    public struct Item: Codable, Sendable, Hashable, Identifiable {
        public var id: String
        public var title: String
        public var state: TaskState
        public var updatedAt: Date
        public init(id: String, title: String, state: TaskState, updatedAt: Date) {
            self.id = id; self.title = title; self.state = state; self.updatedAt = updatedAt
        }
    }

    public init(generatedAt: Date = Date(), pendingApprovalCount: Int = 0,
                recentTasks: [Item] = [], workerOnline: Bool = false) {
        self.generatedAt = generatedAt
        self.pendingApprovalCount = pendingApprovalCount
        self.recentTasks = recentTasks
        self.workerOnline = workerOnline
    }

    /// Whether the snapshot is old enough that the watch should re-fetch before trusting it.
    public func isStale(asOf now: Date = Date(), maxAge: TimeInterval = 120) -> Bool {
        now.timeIntervalSince(generatedAt) > maxAge
    }

    // WCSession application context must be a [String: Any] of plist types; round-trip via JSON.
    public func asApplicationContext() throws -> [String: Any] {
        let data = try Wire.encoder.encode(self)
        let obj = try JSONSerialization.jsonObject(with: data)
        return (obj as? [String: Any]) ?? [:]
    }

    public static func from(applicationContext: [String: Any]) -> WatchSnapshot? {
        guard let data = try? JSONSerialization.data(withJSONObject: applicationContext) else { return nil }
        return try? Wire.decoder.decode(WatchSnapshot.self, from: data)
    }
}
