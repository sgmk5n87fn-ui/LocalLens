// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "LocalLens",
    platforms: [.macOS(.v14)],
    products: [.executable(name: "LocalLens", targets: ["LocalLens"])],
    targets: [.executableTarget(name: "LocalLens", swiftSettings: [.swiftLanguageMode(.v5)])]
)
