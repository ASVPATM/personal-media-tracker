import AppKit
import Foundation
import PMTHostCore

@MainActor
public final class AppDelegate: NSObject, NSApplicationDelegate, PMTCoreSupervisorDelegate {
    private let parsedArgs: PMTHostArguments
    private let helperURL: URL?
    private let appVersion: String
    private let defaultsStore: PMTHostDefaultsStore
    private let windowController: MainWindowController
    private var supervisor: PMTCoreSupervisor?
    private var shuttingDown = false
    private var quitConfirmed = false
    private var startingCore = false

    public init(
        parsedArgs: PMTHostArguments,
        helperURL: URL?,
        appVersion: String
    ) {
        self.parsedArgs = parsedArgs
        self.helperURL = helperURL
        self.appVersion = appVersion
        let isolated = parsedArgs.isolated || (parsedArgs.dataDir != nil)
            || ProcessInfo.processInfo.environment["PMT_HOST_ISOLATED"] == "1"
        let profileKey = parsedArgs.dataDir ?? "default"
        self.defaultsStore = PMTHostDefaultsStore(isolated: isolated, profileKey: profileKey)
        self.windowController = MainWindowController(
            defaultsStore: defaultsStore,
            useNonPersistentWebStore: isolated,
            dataDirOverride: parsedArgs.dataDir
        )
        super.init()
    }

    public func applicationDidFinishLaunching(_ notification: Notification) {
        setupMainMenu()
        windowController.onRetryRequested = { [weak self] in
            self?.startCore()
        }
        windowController.presentWindow()

        if parsedArgs.nativeWindowSmoke {
            windowController.updateStartupStage("initializing")
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.15) { [weak self] in
                self?.quitConfirmed = true
                NSApp.terminate(nil)
            }
            return
        }

        startCore()
    }

    public func applicationShouldHandleReopen(
        _ sender: NSApplication,
        hasVisibleWindows flag: Bool
    ) -> Bool {
        windowController.presentWindow()
        return true
    }

    public func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        if quitConfirmed {
            return .terminateNow
        }
        if shuttingDown {
            return .terminateLater
        }
        shuttingDown = true

        Task { @MainActor in
            let allowQuit = await windowController.dispatchHostCommand("guardedQuit")
            if !allowQuit {
                self.shuttingDown = false
                NSApp.reply(toApplicationShouldTerminate: false)
                return
            }
            self.windowController.persistWindowGeometry()
            if let supervisor = self.supervisor {
                guard await supervisor.requestShutdown(timeoutSeconds: 10.0) else {
                    self.shuttingDown = false
                    NSApp.reply(toApplicationShouldTerminate: false)
                    self.windowController.presentWindow()
                    return
                }
            }
            self.defaultsStore.cleanupIfIsolated()
            self.quitConfirmed = true
            NSApp.reply(toApplicationShouldTerminate: true)
        }
        return .terminateLater
    }

    public func performPreparedUpdateInstall() async -> Bool {
        guard let supervisor else { return false }
        let (ok, _, _) = await supervisor.requestPrepareUpdateInstall()
        if ok {
            guard await supervisor.requestShutdown(timeoutSeconds: 10.0) else { return false }
            quitConfirmed = true
            NSApp.terminate(nil)
        }
        return ok
    }

    private func startCore() {
        guard !startingCore, !shuttingDown else { return }
        guard let helperURL else {
            windowController.showStartupFailure(
                message: "The Personal Media Tracker core helper could not be located inside the application bundle."
            )
            return
        }
        startingCore = true
        windowController.updateStartupStage("initializing")
        Task { @MainActor in
            defer { self.startingCore = false }
            // Retry owns the existing helper until it has actually stopped.
            // Starting a second core would hit the profile lock and leak the first.
            if let previous = self.supervisor {
                guard await previous.requestShutdown() else {
                    self.windowController.showStartupFailure(message: "PMT is still finishing background work. Wait a moment, then click Retry.")
                    return
                }
            }
            guard !self.shuttingDown else { return }
            let bundleURL = PMTBundlePaths.outerAppBundleURL(from: Bundle.main.bundleURL)
            let next = PMTCoreSupervisor(
                helperURL: helperURL,
                expectedVersion: self.appVersion,
                appBundlePath: bundleURL,
                arguments: self.parsedArgs
            )
            next.delegate = self
            self.supervisor = next
            next.start()
        }
    }

    public func supervisor(_ supervisor: PMTCoreSupervisor, didUpdateState state: PMTCoreSupervisorState) {
        guard self.supervisor === supervisor else { return }
        switch state {
        case .idle:
            break
        case let .starting(stage):
            windowController.updateStartupStage(stage)
        case let .ready(payload):
            let remoteOverride = parsedArgs.connectURL.flatMap(URL.init(string:))
            windowController.loadReadyPayload(payload, remoteConnectOverride: remoteOverride)
        case let .alreadyRunning(activatable, targetPid, message):
            if activatable, let pid = targetPid,
               let running = NSRunningApplication(processIdentifier: pid)
            {
                running.activate(options: [.activateAllWindows, .activateIgnoringOtherApps])
                quitConfirmed = true
                NSApp.terminate(nil)
            } else {
                windowController.showStartupFailure(message: message)
            }
        case let .failed(code, message):
            if code == "shutdown_incomplete" {
                windowController.showBackgroundWorkMessage(message)
            } else {
                windowController.showStartupFailure(message: message)
            }
        case .stopped:
            break
        }
    }

    private func setupMainMenu() {
        let mainMenu = NSMenu()

        let appMenuItem = NSMenuItem()
        mainMenu.addItem(appMenuItem)
        let appMenu = NSMenu()
        appMenu.addItem(
            withTitle: "About Personal Media Tracker",
            action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)),
            keyEquivalent: ""
        )
        appMenu.addItem(.separator())
        let settingsItem = NSMenuItem(
            title: "Settings…",
            action: #selector(menuOpenSettings),
            keyEquivalent: ","
        )
        appMenu.addItem(settingsItem)
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Hide Personal Media Tracker", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        let hideOthers = NSMenuItem(title: "Hide Others", action: #selector(NSApplication.hideOtherApplications(_:)), keyEquivalent: "h")
        hideOthers.keyEquivalentModifierMask = [.command, .option]
        appMenu.addItem(hideOthers)
        appMenu.addItem(withTitle: "Show All", action: #selector(NSApplication.unhideAllApplications(_:)), keyEquivalent: "")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Quit Personal Media Tracker", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appMenuItem.submenu = appMenu

        let fileMenuItem = NSMenuItem()
        mainMenu.addItem(fileMenuItem)
        let fileMenu = NSMenu(title: "File")
        fileMenu.addItem(withTitle: "Quick Add…", action: #selector(menuQuickAdd), keyEquivalent: "n")
        fileMenu.addItem(withTitle: "Find…", action: #selector(menuFocusSearch), keyEquivalent: "f")
        fileMenu.addItem(.separator())
        fileMenu.addItem(withTitle: "Close Window", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        fileMenuItem.submenu = fileMenu

        let editMenuItem = NSMenuItem()
        mainMenu.addItem(editMenuItem)
        let editMenu = NSMenu(title: "Edit")
        editMenu.addItem(withTitle: "Undo", action: Selector(("undo:")), keyEquivalent: "z")
        editMenu.addItem(withTitle: "Redo", action: Selector(("redo:")), keyEquivalent: "Z")
        editMenu.addItem(.separator())
        editMenu.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editMenuItem.submenu = editMenu

        let viewMenuItem = NSMenuItem()
        mainMenu.addItem(viewMenuItem)
        let viewMenu = NSMenu(title: "View")
        viewMenu.addItem(withTitle: "Reload", action: #selector(menuGuardedReload), keyEquivalent: "r")
        viewMenu.addItem(.separator())
        viewMenu.addItem(withTitle: "Enter Full Screen", action: #selector(NSWindow.toggleFullScreen(_:)), keyEquivalent: "f")
        viewMenu.items.last?.keyEquivalentModifierMask = [.command, .control]
        viewMenuItem.submenu = viewMenu

        let windowMenuItem = NSMenuItem()
        mainMenu.addItem(windowMenuItem)
        let windowMenu = NSMenu(title: "Window")
        windowMenu.addItem(withTitle: "Minimize", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        windowMenu.addItem(withTitle: "Zoom", action: #selector(NSWindow.performZoom(_:)), keyEquivalent: "")
        windowMenuItem.submenu = windowMenu

        NSApp.mainMenu = mainMenu
        NSApp.windowsMenu = windowMenu
    }

    @objc private func menuOpenSettings() {
        windowController.presentWindow()
        Task { @MainActor in
            _ = await windowController.dispatchHostCommand("openSettings")
        }
    }

    @objc private func menuQuickAdd() {
        windowController.presentWindow()
        Task { @MainActor in
            _ = await windowController.dispatchHostCommand("openQuickAdd")
        }
    }

    @objc private func menuFocusSearch() {
        windowController.presentWindow()
        Task { @MainActor in
            _ = await windowController.dispatchHostCommand("focusSearch")
        }
    }

    @objc private func menuGuardedReload() {
        Task { @MainActor in
            _ = await windowController.dispatchHostCommand("guardedReload")
        }
    }
}
