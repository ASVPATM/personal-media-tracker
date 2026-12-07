import AppKit
import Foundation
import PMTHostCore

let rawArgs = Array(CommandLine.arguments.dropFirst())
let parsed = PMTHostArguments.parse(rawArgs)
let helperURL = PMTBundlePaths.locateCoreHelperExecutable()

if parsed.forwardCLIOnly {
    guard let helperURL else {
        FileHandle.standardError.write(
            Data("Personal Media Tracker: core helper executable not found.\n".utf8)
        )
        exit(2)
    }
    exit(PMTBundlePaths.forwardCLICommand(helperURL: helperURL, arguments: rawArgs))
}

let appVersion =
    (Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String)
    ?? ProcessInfo.processInfo.environment["PMT_APP_VERSION"]
    ?? "3.2.2"

MainActor.assumeIsolated {
    let application = NSApplication.shared
    application.setActivationPolicy(.regular)
    let delegate = AppDelegate(
        parsedArgs: parsed,
        helperURL: helperURL,
        appVersion: appVersion
    )
    application.delegate = delegate
    application.run()
}
