// swift-tools-version: 6.0
// AssistantKit — shared, platform-agnostic layer for the iOS and watchOS apps.
// Builds with Swift 6. Deployment baselines match the device target: iOS 17 / watchOS 10.
import PackageDescription

let package = Package(
    name: "AssistantKit",
    platforms: [
        // Apple Watch SE (2nd gen, 2022) tops out at watchOS 26; we target 10.0 for max reach.
        .iOS(.v17),
        .watchOS(.v10),
        .macOS(.v14) // host-only, so AssistantKitTests can run on a Mac via `swift test`.
    ],
    products: [
        .library(name: "AssistantKit", targets: ["AssistantKit"])
    ],
    targets: [
        .target(
            name: "AssistantKit",
            path: "Sources/AssistantKit",
            swiftSettings: [
                .swiftLanguageMode(.v6)
            ]
        ),
        .testTarget(
            name: "AssistantKitTests",
            dependencies: ["AssistantKit"],
            path: "Tests/AssistantKitTests",
            resources: [
                // Contract fixtures copied from ROOT/contracts/fixtures so Codable round-trips
                // are checked against the single source of truth.
                .copy("Fixtures")
            ],
            swiftSettings: [
                .swiftLanguageMode(.v6)
            ]
        )
    ]
)
