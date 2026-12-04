import AppKit
import Foundation
import PMTHostCore
import WebKit

private final class PMTToolbarDragView: NSView {
    override var mouseDownCanMoveWindow: Bool { true }

    override func hitTest(_ point: NSPoint) -> NSView? {
        let converted = convert(point, from: superview)
        return bounds.contains(converted) ? self : nil
    }
}

@MainActor
public final class MainWindowController: NSWindowController, NSWindowDelegate, WKNavigationDelegate, WKUIDelegate, PMTBridgeHostDelegate {
    private let defaultsStore: PMTHostDefaultsStore
    private let bridge = PMTNativeBridge()
    private let containerView = NSView()
    private let statusView = NSView()
    private let statusTitle = NSTextField(labelWithString: "Personal Media Tracker")
    private let statusDetail = NSTextField(labelWithString: "Preparing your library…")
    private let statusSpinner = NSProgressIndicator()
    private let retryButton = NSButton(title: "Retry", target: nil, action: nil)
    private let dragStripView = PMTToolbarDragView()

    public private(set) var webView: WKWebView?
    public private(set) var trustedLocalOrigin: URL?
    public private(set) var nativeBridgeToken: String = ""
    public var dataDirOverride: String?
    public var onRetryRequested: (() -> Void)?
    public var onWindowHiddenOrMoved: (() -> Void)?

    private var cachedAppearance: PMTHostPresentationCache
    private let useNonPersistentWebStore: Bool
    private var appearanceObservation: NSKeyValueObservation?
    private var currentReadyURL: URL?

    public var hostWindow: NSWindow? { window }
    public var hostWebView: WKWebView? { webView }

    public init(
        defaultsStore: PMTHostDefaultsStore,
        useNonPersistentWebStore: Bool,
        dataDirOverride: String?
    ) {
        self.defaultsStore = defaultsStore
        self.useNonPersistentWebStore = useNonPersistentWebStore
        self.dataDirOverride = dataDirOverride
        let cached = defaultsStore.loadPresentationCache() ?? PMTHostPresentationCache(
            windowFrame: nil,
            theme: "system",
            backgroundColorHex: PMTAppearanceMath.resolveBackgroundHex(
                theme: "system",
                customHex: nil,
                backgroundMode: "adaptive",
                backgroundStrength: 16,
                systemDark: PMTAppearanceController.prefersDarkAppearance()
            ),
            backgroundMode: "adaptive",
            backgroundStrength: 16
        )
        self.cachedAppearance = cached

        let screenRects = NSScreen.screens.map(\.visibleFrame)
        let initialFrame = PMTWindowGeometry.clampedFrame(stored: cached.windowFrame, visibleScreens: screenRects)
        let style: NSWindow.StyleMask = [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView]
        let window = NSWindow(
            contentRect: initialFrame,
            styleMask: style,
            backing: .buffered,
            defer: false
        )
        window.title = "Personal Media Tracker"
        window.minSize = NSSize(
            width: PMTWindowGeometry.minimumWidth,
            height: PMTWindowGeometry.minimumHeight
        )
        window.isReleasedWhenClosed = false
        window.collectionBehavior.insert(.fullScreenPrimary)

        super.init(window: window)
        window.delegate = self
        bridge.delegate = self

        _ = PMTAppearanceController.applyTitlebar(
            to: window,
            backgroundHex: cached.backgroundColorHex,
            theme: cached.theme
        )

        setupLayout(in: window)
        observeSystemAppearance()
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    private func setupLayout(in window: NSWindow) {
        containerView.wantsLayer = true
        containerView.translatesAutoresizingMaskIntoConstraints = false
        window.contentView = containerView

        statusView.translatesAutoresizingMaskIntoConstraints = false
        containerView.addSubview(statusView)

        statusTitle.font = NSFont.systemFont(ofSize: 20, weight: .semibold)
        statusTitle.alignment = .center
        statusTitle.translatesAutoresizingMaskIntoConstraints = false

        statusDetail.font = NSFont.systemFont(ofSize: 13, weight: .regular)
        statusDetail.textColor = .secondaryLabelColor
        statusDetail.alignment = .center
        statusDetail.lineBreakMode = .byWordWrapping
        statusDetail.maximumNumberOfLines = 4
        statusDetail.translatesAutoresizingMaskIntoConstraints = false

        statusSpinner.style = .spinning
        statusSpinner.controlSize = .regular
        statusSpinner.isDisplayedWhenStopped = false
        statusSpinner.translatesAutoresizingMaskIntoConstraints = false
        statusSpinner.startAnimation(nil)

        retryButton.bezelStyle = .rounded
        retryButton.isHidden = true
        retryButton.target = self
        retryButton.action = #selector(handleRetryTapped)
        retryButton.translatesAutoresizingMaskIntoConstraints = false

        statusView.addSubview(statusTitle)
        statusView.addSubview(statusDetail)
        statusView.addSubview(statusSpinner)
        statusView.addSubview(retryButton)

        dragStripView.translatesAutoresizingMaskIntoConstraints = false
        containerView.addSubview(dragStripView)

        NSLayoutConstraint.activate([
            statusView.centerXAnchor.constraint(equalTo: containerView.centerXAnchor),
            statusView.centerYAnchor.constraint(equalTo: containerView.centerYAnchor),
            statusView.widthAnchor.constraint(lessThanOrEqualToConstant: 460),
            statusView.leadingAnchor.constraint(greaterThanOrEqualTo: containerView.leadingAnchor, constant: 24),
            statusView.trailingAnchor.constraint(lessThanOrEqualTo: containerView.trailingAnchor, constant: -24),

            statusSpinner.topAnchor.constraint(equalTo: statusView.topAnchor),
            statusSpinner.centerXAnchor.constraint(equalTo: statusView.centerXAnchor),

            statusTitle.topAnchor.constraint(equalTo: statusSpinner.bottomAnchor, constant: 14),
            statusTitle.leadingAnchor.constraint(equalTo: statusView.leadingAnchor),
            statusTitle.trailingAnchor.constraint(equalTo: statusView.trailingAnchor),

            statusDetail.topAnchor.constraint(equalTo: statusTitle.bottomAnchor, constant: 8),
            statusDetail.leadingAnchor.constraint(equalTo: statusView.leadingAnchor),
            statusDetail.trailingAnchor.constraint(equalTo: statusView.trailingAnchor),

            retryButton.topAnchor.constraint(equalTo: statusDetail.bottomAnchor, constant: 16),
            retryButton.centerXAnchor.constraint(equalTo: statusView.centerXAnchor),
            retryButton.bottomAnchor.constraint(equalTo: statusView.bottomAnchor),

            dragStripView.topAnchor.constraint(equalTo: containerView.topAnchor),
            dragStripView.leadingAnchor.constraint(equalTo: containerView.leadingAnchor, constant: 76),
            dragStripView.trailingAnchor.constraint(equalTo: containerView.trailingAnchor),
            dragStripView.heightAnchor.constraint(equalToConstant: 28),
        ])
    }

    private func observeSystemAppearance() {
        appearanceObservation = NSApp.observe(\.effectiveAppearance, options: [.new]) { [weak self] _, _ in
            Task { @MainActor in
                guard let self, self.cachedAppearance.theme == "system", let window = self.window else { return }
                let hex = PMTAppearanceMath.resolveBackgroundHex(
                    theme: "system",
                    customHex: nil,
                    backgroundMode: self.cachedAppearance.backgroundMode,
                    backgroundStrength: self.cachedAppearance.backgroundStrength,
                    systemDark: PMTAppearanceController.prefersDarkAppearance()
                )
                _ = PMTAppearanceController.applyTitlebar(to: window, backgroundHex: hex, theme: "system")
            }
        }
    }

    public func updateStartupStage(_ stage: String) {
        let message: String
        switch stage {
        case "migration", "migrations":
            message = "Updating your local library database…"
        case "taxonomy":
            message = "Refreshing library metadata…"
        case "starting_server", "server_ready":
            message = "Starting the local application server…"
        default:
            message = "Preparing your library…"
        }
        statusTitle.stringValue = "Personal Media Tracker"
        statusDetail.stringValue = message
        retryButton.isHidden = true
        statusSpinner.startAnimation(nil)
        statusView.isHidden = false
    }

    public func showStartupFailure(message: String) {
        statusTitle.stringValue = "Personal Media Tracker could not start"
        statusDetail.stringValue = message
        statusSpinner.stopAnimation(nil)
        retryButton.isHidden = false
        statusView.isHidden = false
        webView?.isHidden = true
    }

    public func loadReadyPayload(_ payload: PMTReadyPayload, remoteConnectOverride: URL? = nil) {
        self.trustedLocalOrigin = payload.origin
        self.nativeBridgeToken = payload.nativeBridgeToken

        let targetURL: URL
        let allowBridge: Bool
        if let explicitRemote = remoteConnectOverride {
            targetURL = explicitRemote
            allowBridge = false
        } else if let savedRemote = payload.remoteUrl {
            targetURL = savedRemote
            allowBridge = false
        } else {
            var components = URLComponents(url: payload.origin, resolvingAgainstBaseURL: false) ?? URLComponents()
            components.queryItems = [
                URLQueryItem(name: "desktop", value: "macos"),
                URLQueryItem(name: "ui", value: payload.uiRevision),
            ]
            targetURL = components.url ?? payload.origin
            allowBridge = true
        }
        currentReadyURL = targetURL
        rebuildAndLoadWebView(url: targetURL, allowBridge: allowBridge, authToken: allowBridge ? payload.nativeBridgeToken : "")
    }

    private func rebuildAndLoadWebView(url: URL, allowBridge: Bool, authToken: String) {
        if let existing = webView {
            existing.configuration.userContentController.removeScriptMessageHandler(forName: PMTNativeBridge.messageHandlerName)
            existing.removeFromSuperview()
            webView = nil
        }

        let config = WKWebViewConfiguration()
        config.websiteDataStore = useNonPersistentWebStore ? .nonPersistent() : .default()
        config.preferences.javaScriptCanOpenWindowsAutomatically = false
        let contentController = WKUserContentController()
        bridge.setEnabled(allowBridge)
        if allowBridge {
            contentController.addScriptMessageHandler(
                bridge,
                contentWorld: .page,
                name: PMTNativeBridge.messageHandlerName
            )
            if let tokenScript = PMTNativeBridge.makeAuthInjectionScript(token: authToken) {
                contentController.addUserScript(tokenScript)
            }
        }
        config.userContentController = contentController

        let created = WKWebView(frame: containerView.bounds, configuration: config)
        created.translatesAutoresizingMaskIntoConstraints = false
        created.navigationDelegate = self
        created.uiDelegate = self
        created.setValue(false, forKey: "drawsBackground")
        created.allowsBackForwardNavigationGestures = false
        created.isHidden = true

        containerView.addSubview(created, positioned: .below, relativeTo: dragStripView)
        NSLayoutConstraint.activate([
            created.topAnchor.constraint(equalTo: containerView.topAnchor),
            created.leadingAnchor.constraint(equalTo: containerView.leadingAnchor),
            created.trailingAnchor.constraint(equalTo: containerView.trailingAnchor),
            created.bottomAnchor.constraint(equalTo: containerView.bottomAnchor),
        ])
        webView = created
        created.load(URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData))
    }

    @objc private func handleRetryTapped() {
        onRetryRequested?()
    }

    public func presentWindow() {
        guard let window else { return }
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    public func persistWindowGeometry() {
        guard let window else { return }
        let frame = window.frame
        cachedAppearance.windowFrame = PMTWindowFrame(
            width: frame.size.width,
            height: frame.size.height,
            x: frame.origin.x,
            y: frame.origin.y
        )
        defaultsStore.savePresentationCache(cachedAppearance)
    }

    public func showBackgroundWorkMessage(_ message: String) {
        presentWindow()
        guard let window, window.attachedSheet == nil else { return }
        let alert = NSAlert()
        alert.messageText = "PMT is still open"
        alert.informativeText = message
        alert.addButton(withTitle: "OK")
        alert.beginSheetModal(for: window)
    }

    public func dispatchHostCommand(_ action: String, workspace: String? = nil) async -> Bool {
        guard let webView, !webView.isHidden else {
            return action == "guardedQuit"
        }
        if action == "guardedQuit", let window, !window.isVisible {
            let dirty = (try? await webView.evaluateJavaScript("Boolean(window.__pmtHasUnsavedEdits?.())")) as? Bool ?? false
            if dirty {
                presentWindow()
            }
        }
        var args: [String: Any] = ["action": action]
        if let workspace {
            args["workspace"] = workspace
        }
        let script = """
        if (window.PMTNativeHost?.dispatchHostCommandAsync) {
          return await window.PMTNativeHost.dispatchHostCommandAsync(command);
        }
        if (window.PMTNativeHost?.dispatchHostCommand) {
          const result = window.PMTNativeHost.dispatchHostCommand(command);
          return result?.ok !== false && result?.handled !== false;
        }
        return command.action !== 'guardedQuit';
        """
        do {
            let value = try await webView.callAsyncJavaScript(
                script,
                arguments: ["command": args],
                in: nil,
                contentWorld: .page
            )
            if let boolResult = value as? Bool {
                return boolResult
            }
            return false
        } catch {
            if action == "guardedQuit" {
                showBackgroundWorkMessage("PMT could not check for unsaved changes. Wait for the page to respond, then try quitting again.")
            }
            return false
        }
    }

    // MARK: - NSWindowDelegate

    public func windowShouldClose(_ sender: NSWindow) -> Bool {
        // Red close button hides PMT without destroying the window/Unsaved editor state.
        persistWindowGeometry()
        sender.orderOut(nil)
        onWindowHiddenOrMoved?()
        return false
    }

    public func windowDidResize(_ notification: Notification) {
        persistWindowGeometry()
    }

    public func windowDidMove(_ notification: Notification) {
        persistWindowGeometry()
    }

    // MARK: - WKNavigationDelegate & WKUIDelegate

    public func webView(
        _ webView: WKWebView,
        decidePolicyFor navigationAction: WKNavigationAction,
        decisionHandler: @escaping (WKNavigationActionPolicy) -> Void
    ) {
        guard let targetURL = navigationAction.request.url else {
            decisionHandler(.cancel)
            return
        }
        if let trustedLocalOrigin, PMTNavigationPolicy.isSameOrigin(targetURL, trustedOrigin: trustedLocalOrigin) {
            bridge.setEnabled(true)
            decisionHandler(.allow)
            return
        }
        if let readyRemote = currentReadyURL, PMTNavigationPolicy.isSameOrigin(targetURL, trustedOrigin: readyRemote) {
            bridge.setEnabled(false)
            decisionHandler(.allow)
            return
        }
        if navigationAction.navigationType == .linkActivated,
           let external = PMTNavigationPolicy.validatedExternalURL(targetURL.absoluteString)
        {
            NSWorkspace.shared.open(external)
        }
        decisionHandler(.cancel)
    }

    public func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        statusSpinner.stopAnimation(nil)
        statusView.isHidden = true
        webView.isHidden = false
    }

    public func webView(
        _ webView: WKWebView,
        didFailProvisionalNavigation navigation: WKNavigation!,
        withError error: Error
    ) {
        showStartupFailure(message: "Could not load the local Personal Media Tracker view.")
    }

    public func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        // Surface recovery cleanly rather than silently discarding unsaved editor state.
        showStartupFailure(message: "The application display process terminated unexpectedly. Click Retry to reload your library.")
    }

    public func webView(
        _ webView: WKWebView,
        runOpenPanelWith parameters: WKOpenPanelParameters,
        initiatedByFrame frame: WKFrameInfo,
        completionHandler: @escaping ([URL]?) -> Void
    ) {
        guard
            frame.isMainFrame,
            let frameURL = frame.request.url ?? webView.url,
            let trustedLocalOrigin,
            PMTNavigationPolicy.isSameOrigin(frameURL, trustedOrigin: trustedLocalOrigin)
        else {
            completionHandler(nil)
            return
        }
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        panel.canChooseDirectories = parameters.allowsDirectories
        panel.canChooseFiles = true
        guard let window else {
            completionHandler(panel.runModal() == .OK ? panel.urls : nil)
            return
        }
        panel.beginSheetModal(for: window) { response in
            completionHandler(response == .OK ? panel.urls : nil)
        }
    }

    // MARK: - PMTBridgeHostDelegate

    public func bridgeDidApplyAppearance(
        theme: String,
        backgroundColorHex: String,
        backgroundMode: String,
        backgroundStrength: Double
    ) {
        cachedAppearance.theme = theme
        cachedAppearance.backgroundColorHex = backgroundColorHex
        cachedAppearance.backgroundMode = backgroundMode
        cachedAppearance.backgroundStrength = backgroundStrength
        defaultsStore.savePresentationCache(cachedAppearance)
    }

    public func bridgeDidRequestUpdateInstall() async -> Bool {
        // Handled by AppDelegate supervisor reference when wired.
        guard let appDelegate = NSApp.delegate as? AppDelegate else { return false }
        return await appDelegate.performPreparedUpdateInstall()
    }
}
