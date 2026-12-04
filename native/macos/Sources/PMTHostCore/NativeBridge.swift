import AppKit
import Foundation
import WebKit

@MainActor
public protocol PMTBridgeHostDelegate: AnyObject {
    var hostWindow: NSWindow? { get }
    var hostWebView: WKWebView? { get }
    var trustedLocalOrigin: URL? { get }
    var nativeBridgeToken: String { get }
    var dataDirOverride: String? { get }
    func bridgeDidApplyAppearance(
        theme: String,
        backgroundColorHex: String,
        backgroundMode: String,
        backgroundStrength: Double
    )
    func bridgeDidRequestUpdateInstall() async -> Bool
}

@MainActor
public final class PMTNativeBridge: NSObject, WKScriptMessageHandlerWithReply {
    public static let messageHandlerName = "pmtHost"

    public weak var delegate: PMTBridgeHostDelegate?
    private var enabledForCurrentOrigin = false

    public func setEnabled(_ enabled: Bool) {
        enabledForCurrentOrigin = enabled
    }

    public static func makeAuthInjectionScript(token: String) -> WKUserScript? {
        guard !token.isEmpty else { return nil }
        guard
            let encodedData = try? JSONSerialization.data(withJSONObject: token, options: [.fragmentsAllowed]),
            let jsonLiteral = String(data: encodedData, encoding: .utf8)
        else {
            return nil
        }
        let source = """
        (() => {
          try {
            Object.defineProperty(window, '__PMT_NATIVE_HOST_AUTH__', {
              value: \(jsonLiteral),
              configurable: false,
              enumerable: false,
              writable: false
            });
          } catch (_) {}
        })();
        """
        return WKUserScript(source: source, injectionTime: .atDocumentStart, forMainFrameOnly: true)
    }

    public func userContentController(
        _ userContentController: WKUserContentController,
        didReceive message: WKScriptMessage,
        replyHandler: @escaping (Any?, String?) -> Void
    ) {
        guard enabledForCurrentOrigin, let delegate, let trustedOrigin = delegate.trustedLocalOrigin else {
            replyHandler(
                [
                    "ok": false,
                    "status": "forbidden",
                    "error": ["code": "bridge_disabled", "message": "Native actions are restricted to the local trusted origin."],
                ],
                nil
            )
            return
        }
        guard message.frameInfo.isMainFrame else {
            replyHandler(
                [
                    "ok": false,
                    "status": "forbidden",
                    "error": ["code": "subframe_rejected", "message": "Subframes cannot invoke native host actions."],
                ],
                nil
            )
            return
        }
        guard
            let frameURL = message.frameInfo.request.url ?? delegate.hostWebView?.url,
            PMTNavigationPolicy.isSameOrigin(frameURL, trustedOrigin: trustedOrigin)
        else {
            replyHandler(
                [
                    "ok": false,
                    "status": "forbidden",
                    "error": ["code": "foreign_origin", "message": "Foreign origins cannot invoke native host actions."],
                ],
                nil
            )
            return
        }
        guard
            let body = message.body as? [String: Any],
            (body["protocol"] as? Int) == PMTProtocolConstants.protocolVersion,
            let method = body["method"] as? String,
            PMTNavigationPolicy.allowedBridgeMethods.contains(method)
        else {
            replyHandler(
                [
                    "ok": false,
                    "status": "invalid",
                    "error": ["code": "invalid_message", "message": "Unsupported native bridge payload."],
                ],
                nil
            )
            return
        }
        let payload = body["payload"] as? [String: Any] ?? [:]

        Task { @MainActor in
            let response = await self.handle(method: method, payload: payload, delegate: delegate, trustedOrigin: trustedOrigin)
            replyHandler(response, nil)
        }
    }

    private func handle(
        method: String,
        payload: [String: Any],
        delegate: PMTBridgeHostDelegate,
        trustedOrigin: URL
    ) async -> [String: Any] {
        switch method {
        case "getCapabilities":
            return [
                "ok": true,
                "result": [
                    "protocol": PMTProtocolConstants.protocolVersion,
                    "hostKind": "macos-swift",
                    "nativeActions": true,
                    "dialogMode": "browser-modal",
                    "supportedOperations": Array(PMTNavigationPolicy.allowedBridgeMethods).sorted(),
                ],
            ]

        case "setWindowAppearance":
            let color = payload["backgroundColor"] as? String ?? ""
            guard PMTAppearanceMath.isValidHexColor(color) else {
                return [
                    "ok": false,
                    "status": "invalid",
                    "error": ["code": "invalid_color", "message": "Invalid background color."],
                ]
            }
            let theme = payload["theme"] as? String ?? "system"
            let mode = payload["backgroundMode"] as? String ?? "adaptive"
            let strength = (payload["backgroundStrength"] as? NSNumber)?.doubleValue ?? 16.0
            let applied: Bool
            if let window = delegate.hostWindow {
                applied = PMTAppearanceController.applyTitlebar(to: window, backgroundHex: color, theme: theme)
            } else {
                applied = false
            }
            delegate.bridgeDidApplyAppearance(
                theme: theme,
                backgroundColorHex: color,
                backgroundMode: mode,
                backgroundStrength: strength
            )
            return ["ok": applied, "status": applied ? "applied" : "failed"]

        case "setApplicationIcon":
            let bg = payload["backgroundColor"] as? String ?? ""
            let fg = payload["textColor"] as? String ?? ""
            let applied = PMTAppearanceController.applyDockIcon(backgroundHex: bg, textHex: fg)
            if !applied {
                return [
                    "ok": false,
                    "status": "invalid",
                    "error": ["code": "invalid_color", "message": "Invalid icon colors."],
                ]
            }
            return ["ok": true, "status": "applied"]

        case "saveExport":
            let path = payload["path"] as? String ?? ""
            return await PMTNativeFileActions.saveExport(
                pathOrURL: path,
                trustedOrigin: trustedOrigin,
                nativeBridgeToken: delegate.nativeBridgeToken,
                cookieStore: delegate.hostWebView?.configuration.websiteDataStore.httpCookieStore,
                parentWindow: delegate.hostWindow
            )

        case "openExternal":
            let url = payload["url"] as? String ?? ""
            return PMTNativeFileActions.openExternal(rawURL: url)

        case "revealFolder":
            let kind = payload["kind"] as? String ?? ""
            return PMTNativeFileActions.revealFolder(kind: kind, dataDirOverride: delegate.dataDirOverride)

        case "installPreparedUpdate":
            let ok = await delegate.bridgeDidRequestUpdateInstall()
            return ["ok": ok, "status": ok ? "installing" : "failed"]

        default:
            return [
                "ok": false,
                "status": "invalid",
                "error": ["code": "unknown_method", "message": "Unknown native host method."],
            ]
        }
    }
}
