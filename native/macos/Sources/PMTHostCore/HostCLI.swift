import Foundation

public struct PMTHostArguments: Equatable, Sendable {
    public var dataDir: String?
    public var host: String?
    public var port: Int?
    public var connectURL: String?
    public var smokeTest: Bool = false
    public var nativeWindowSmoke: Bool = false
    public var isolated: Bool = false
    public var browserFallback: Bool = false
    public var noOpen: Bool = false
    public var forwardCLIOnly: Bool = false
    public var rawArgs: [String] = []

    public init() {}

    public static func parse(_ args: [String]) -> PMTHostArguments {
        var parsed = PMTHostArguments()
        parsed.rawArgs = args
        let maintenanceCommands: Set<String> = [
            "server",
            "worker",
            "backup",
            "verify-backup",
            "restore",
            "migrate-database",
            "setup-owner",
            "recover-server-account",
            "server-readiness",
            "desktop-readiness",
        ]

        var index = 0
        while index < args.count {
            let arg = args[index]
            if arg.hasPrefix("-psn_") {
                index += 1
                continue
            }
            switch arg {
            case "--version", "-V", "--help", "-h":
                parsed.forwardCLIOnly = true
            case "--smoke-test":
                parsed.smokeTest = true
                parsed.forwardCLIOnly = true
            case "--native-window-smoke":
                parsed.nativeWindowSmoke = true
                parsed.isolated = true
            case "--isolated":
                parsed.isolated = true
            case "--browser", "--no-open":
                if arg == "--browser" { parsed.browserFallback = true }
                if arg == "--no-open" { parsed.noOpen = true }
                parsed.forwardCLIOnly = true
            case "--data-dir":
                if index + 1 < args.count {
                    parsed.dataDir = args[index + 1]
                    index += 1
                }
            case "--host":
                if index + 1 < args.count {
                    parsed.host = args[index + 1]
                    index += 1
                }
            case "--port":
                if index + 1 < args.count, let val = Int(args[index + 1]) {
                    parsed.port = val
                    index += 1
                }
            case "--connect":
                if index + 1 < args.count {
                    parsed.connectURL = args[index + 1]
                    index += 1
                }
            default:
                if maintenanceCommands.contains(arg) {
                    parsed.forwardCLIOnly = true
                }
            }
            index += 1
        }
        return parsed
    }
}

public enum PMTBundlePaths {
    public static func outerAppBundleURL(from executableURL: URL = Bundle.main.bundleURL) -> URL? {
        var cursor: URL? = executableURL.standardizedFileURL
        while let current = cursor {
            if current.pathExtension == "app" {
                return current
            }
            let parent = current.deletingLastPathComponent()
            if parent == current { break }
            cursor = parent
        }
        return nil
    }

    public static func locateCoreHelperExecutable(
        bundleURL: URL = Bundle.main.bundleURL,
        environment: [String: String] = ProcessInfo.processInfo.environment
    ) -> URL? {
        if let override = environment["PMT_CORE_EXECUTABLE"], !override.isEmpty {
            let url = URL(fileURLWithPath: override)
            if FileManager.default.isExecutableFile(atPath: url.path) {
                return url
            }
        }
        let candidates = [
            bundleURL.appendingPathComponent("Contents/Helpers/pmt-core/pmt-core"),
            bundleURL.appendingPathComponent("Contents/Resources/pmt-core/pmt-core"),
            bundleURL.appendingPathComponent("Contents/MacOS/pmt-core"),
        ]
        for candidate in candidates where FileManager.default.isExecutableFile(atPath: candidate.path) {
            return candidate
        }
        return nil
    }

    public static func resolvedRuntimeDirectory(kind: String, dataDirOverride: String?) -> URL? {
        guard PMTNavigationPolicy.allowedFolderKinds.contains(kind) else { return nil }
        let baseDataDir: URL
        if let override = dataDirOverride, !override.isEmpty {
            baseDataDir = URL(fileURLWithPath: (override as NSString).expandingTildeInPath).standardizedFileURL
        } else {
            let appSupport = FileManager.default.urls(
                for: .applicationSupportDirectory,
                in: .userDomainMask
            ).first ?? URL(fileURLWithPath: NSHomeDirectory()).appendingPathComponent("Library/Application Support")
            let legacyData = appSupport.appendingPathComponent("Personal Watch Tracker")
            let legacyDb = legacyData.appendingPathComponent("watchtracker.sqlite3")
            let legacyConfig = appSupport.appendingPathComponent("Personal Watch Tracker/preferences.json")
            if FileManager.default.fileExists(atPath: legacyDb.path)
                || FileManager.default.fileExists(atPath: legacyConfig.path)
            {
                baseDataDir = legacyData
            } else {
                baseDataDir = appSupport.appendingPathComponent("Personal Media Tracker")
            }
        }
        switch kind {
        case "data":
            return baseDataDir
        case "backups":
            return baseDataDir.appendingPathComponent("backups")
        case "logs":
            if dataDirOverride != nil {
                return baseDataDir.appendingPathComponent("logs")
            }
            let libraryLogs = FileManager.default.urls(for: .libraryDirectory, in: .userDomainMask).first
                ?? URL(fileURLWithPath: NSHomeDirectory()).appendingPathComponent("Library")
            let appName = baseDataDir.lastPathComponent
            return libraryLogs.appendingPathComponent("Logs").appendingPathComponent(appName)
        default:
            return nil
        }
    }

    public static func forwardCLICommand(
        helperURL: URL,
        arguments: [String]
    ) -> Int32 {
        let filtered = arguments.filter { !$0.hasPrefix("-psn_") }
        let process = Process()
        process.executableURL = helperURL
        process.arguments = filtered
        process.standardInput = FileHandle.standardInput
        process.standardOutput = FileHandle.standardOutput
        process.standardError = FileHandle.standardError
        var env = ProcessInfo.processInfo.environment
        if let bundleURL = outerAppBundleURL(from: Bundle.main.bundleURL) {
            env["WATCHTRACKER_PACKAGED"] = "1"
            env["WATCHTRACKER_BUNDLE_PATH"] = bundleURL.path
        }
        process.environment = env
        do {
            try process.run()
            process.waitUntilExit()
            return process.terminationStatus
        } catch {
            FileHandle.standardError.write(
                Data("Personal Media Tracker: failed to start core helper.\n".utf8)
            )
            return 2
        }
    }
}
