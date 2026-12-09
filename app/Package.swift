// swift-tools-version:6.0
import PackageDescription

let package = Package(
    name: "QwenLocal",
    platforms: [.macOS(.v14)],
    targets: [
        .executableTarget(
            name: "QwenLocal",
            path: "Sources/QwenLocal",
            swiftSettings: [.swiftLanguageMode(.v5)]
        )
    ]
)
