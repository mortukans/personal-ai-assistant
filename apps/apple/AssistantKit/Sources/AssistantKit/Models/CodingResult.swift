import Foundation

/// Machine-verified result the worker submits. Matches openapi `CodingResult` and
/// contracts/schemas/coding-result.schema.json. The model self-report is NOT the result;
/// these fields come from real git/test output captured by the worker.
public struct CodingResult: Codable, Sendable, Hashable {
    public enum Status: String, Codable, Sendable, Hashable {
        case completed, failed, canceled
    }

    public struct TestResult: Codable, Sendable, Hashable {
        public let commandId: String
        public let passed: Int?
        public let failed: Int?
        public let exitCode: Int

        enum CodingKeys: String, CodingKey {
            case commandId = "command_id"
            case passed, failed
            case exitCode = "exit_code"
        }

        public init(commandId: String, passed: Int?, failed: Int?, exitCode: Int) {
            self.commandId = commandId; self.passed = passed; self.failed = failed; self.exitCode = exitCode
        }

        /// Verified green only when the process actually exited 0 with no failures.
        public var isGreen: Bool { exitCode == 0 && (failed ?? 0) == 0 }
    }

    public let taskId: String
    public let status: Status
    public let projectId: String?
    public let branch: String?
    public let summary: String?
    public let filesChanged: [String]?
    public let testResults: [TestResult]?
    public let reviewRequired: Bool?
    public let artifacts: [String]?
    public let commitCreated: Bool?
    public let pushed: Bool?
    public let error: String?

    enum CodingKeys: String, CodingKey {
        case taskId = "task_id"
        case status
        case projectId = "project_id"
        case branch
        case summary
        case filesChanged = "files_changed"
        case testResults = "test_results"
        case reviewRequired = "review_required"
        case artifacts
        case commitCreated = "commit_created"
        case pushed
        case error
    }

    public init(taskId: String, status: Status, projectId: String? = nil, branch: String? = nil,
                summary: String? = nil, filesChanged: [String]? = nil, testResults: [TestResult]? = nil,
                reviewRequired: Bool? = nil, artifacts: [String]? = nil, commitCreated: Bool? = nil,
                pushed: Bool? = nil, error: String? = nil) {
        self.taskId = taskId; self.status = status; self.projectId = projectId; self.branch = branch
        self.summary = summary; self.filesChanged = filesChanged; self.testResults = testResults
        self.reviewRequired = reviewRequired; self.artifacts = artifacts; self.commitCreated = commitCreated
        self.pushed = pushed; self.error = error
    }

    /// `artifacts` holds the ids returned by `POST /v1/tasks/{id}/artifacts` (diff first, then
    /// logs). The diff is identified via `TaskDetail.diffArtifact` (`ArtifactMeta.kind`), never by
    /// a prefix on these ids.
    public var changedFileCount: Int { filesChanged?.count ?? 0 }
}
