// swift-tools-version:5.9
// Meetscribe.app — оболочка в строке меню над Python-движком meetscribe (см. docs/app-spec.md).
// Собирается одними Command Line Tools: ./build.sh
import PackageDescription

let package = Package(
    name: "Meetscribe",
    platforms: [.macOS(.v14)],
    targets: [
        // Всё, что можно проверить без окон: разбор статуса движка, тексты, правила перезапуска.
        .target(name: "MeetscribeCore"),
        .executableTarget(name: "Meetscribe", dependencies: ["MeetscribeCore"]),
        .testTarget(name: "MeetscribeCoreTests", dependencies: ["MeetscribeCore"]),
    ]
)
