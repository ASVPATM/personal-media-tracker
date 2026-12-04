// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "PMTHost",
    platforms: [.macOS(.v12)],
    products: [
        .library(name: "PMTHostCore", targets: ["PMTHostCore"]),
        .executable(name: "PMTHost", targets: ["PMTHost"]),
    ],
    targets: [
        .target(
            name: "PMTHostCore",
            path: "Sources/PMTHostCore",
            swiftSettings: [
                .swiftLanguageMode(.v5)
            ]
        ),
        .executableTarget(
            name: "PMTHost",
            dependencies: ["PMTHostCore"],
            path: "Sources/PMTHost",
            swiftSettings: [
                .swiftLanguageMode(.v5)
            ]
        ),
        .testTarget(
            name: "PMTHostTests",
            dependencies: ["PMTHostCore"],
            path: "Tests/PMTHostTests",
            swiftSettings: [.swiftLanguageMode(.v5)]
        ),
    ]
)
