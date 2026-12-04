import AppKit
import Foundation
import WebKit

private final class PMTSameOriginRedirectBlocker: NSObject, URLSessionTaskDelegate {
    private let trustedOrigin: URL

    init(trustedOrigin: URL) {
        self.trustedOrigin = trustedOrigin
    }

    func urlSession(
        _ session: URLSession,
        task: URLSessionTask,
        willPerformHTTPRedirection response: HTTPURLResponse,
        newRequest request: URLRequest,
        completionHandler: @escaping (URLRequest?) -> Void
    ) {
        if let target = request.url, PMTNavigationPolicy.isSameOrigin(target, trustedOrigin: trustedOrigin) {
            completionHandler(request)
        } else {
            completionHandler(nil)
        }
    }
}

public enum PMTNativeFileActions {
    @MainActor
    public static func openExternal(rawURL: String) -> [String: Any] {
        guard let url = PMTNavigationPolicy.validatedExternalURL(rawURL) else {
            return [
                "ok": false,
                "status": "invalid",
                "error": ["code": "invalid_url", "message": "Only HTTPS and mailto links can open externally."],
            ]
        }
        let opened = NSWorkspace.shared.open(url)
        return ["ok": opened, "status": opened ? "opened" : "failed"]
    }

    @MainActor
    public static func revealFolder(kind: String, dataDirOverride: String?) -> [String: Any] {
        guard let target = PMTBundlePaths.resolvedRuntimeDirectory(kind: kind, dataDirOverride: dataDirOverride) else {
            return [
                "ok": false,
                "status": "invalid",
                "error": ["code": "invalid_folder", "message": "Unsupported folder target."],
            ]
        }
        do {
            try FileManager.default.createDirectory(at: target, withIntermediateDirectories: true)
            let opened = NSWorkspace.shared.selectFile(nil, inFileViewerRootedAtPath: target.path)
            return ["ok": opened, "status": opened ? "opened" : "failed"]
        } catch {
            return [
                "ok": false,
                "status": "failed",
                "error": ["code": "folder_unavailable", "message": "The folder could not be opened automatically."],
            ]
        }
    }

    @MainActor
    public static func saveExport(
        pathOrURL: String,
        trustedOrigin: URL,
        nativeBridgeToken: String,
        cookieStore: WKHTTPCookieStore?,
        parentWindow: NSWindow?
    ) async -> [String: Any] {
        guard
            let exportURL = PMTNavigationPolicy.validatedSameOriginExportURL(
                pathOrURL: pathOrURL,
                trustedOrigin: trustedOrigin
            )
        else {
            return [
                "ok": false,
                "status": "invalid",
                "error": ["code": "invalid_export_url", "message": "Export path must stay on the active PMT origin."],
            ]
        }

        var cookieHeader = ""
        if let cookieStore {
            let cookies = await cookieStore.allCookies()
            let host = trustedOrigin.host?.lowercased() ?? ""
            let matching = cookies.filter { cookie in
                let domain = cookie.domain.trimmingCharacters(in: CharacterSet(charactersIn: ".")).lowercased()
                return domain == host || (host == "127.0.0.1" && domain == "localhost")
            }
            if !matching.isEmpty {
                cookieHeader = matching.map { "\($0.name)=\($0.value)" }.joined(separator: "; ")
            }
        }

        let stagingResult = await downloadExportToTempFile(
            url: exportURL,
            trustedOrigin: trustedOrigin,
            cookieHeader: cookieHeader,
            nativeBridgeToken: nativeBridgeToken
        )
        guard let stagedFile = stagingResult.tempURL else {
            return [
                "ok": false,
                "status": "failed",
                "error": ["code": "export_download_failed", "message": stagingResult.errorMessage ?? "Export could not be downloaded."],
            ]
        }
        defer { try? FileManager.default.removeItem(at: stagedFile) }

        let panel = NSSavePanel()
        panel.nameFieldStringValue = stagingResult.suggestedFilename
        panel.canCreateDirectories = true

        let response: NSApplication.ModalResponse
        if let parentWindow {
            response = await panel.beginSheetModal(for: parentWindow)
        } else {
            response = panel.runModal()
        }
        guard response == .OK, let destination = panel.url else {
            return ["ok": false, "status": "cancelled"]
        }

        do {
            try atomicReplaceFile(sourceTempFile: stagedFile, destination: destination)
            return ["ok": true, "status": "saved"]
        } catch {
            return [
                "ok": false,
                "status": "failed",
                "error": ["code": "export_write_failed", "message": "Export could not be saved. Your library was not changed."],
            ]
        }
    }

    public static func atomicReplaceFile(sourceTempFile: URL, destination: URL) throws {
        let parentDir = destination.deletingLastPathComponent()
        let siblingTemp = parentDir.appendingPathComponent(".\(destination.lastPathComponent).tmp-\(UUID().uuidString)")
        try FileManager.default.copyItem(at: sourceTempFile, to: siblingTemp)
        do {
            _ = try FileManager.default.replaceItemAt(destination, withItemAt: siblingTemp)
        } catch {
            try? FileManager.default.removeItem(at: siblingTemp)
            throw error
        }
    }

    private static func downloadExportToTempFile(
        url: URL,
        trustedOrigin: URL,
        cookieHeader: String,
        nativeBridgeToken: String
    ) async -> (tempURL: URL?, suggestedFilename: String, errorMessage: String?) {
        let redirectDelegate = PMTSameOriginRedirectBlocker(trustedOrigin: trustedOrigin)
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 30
        config.timeoutIntervalForResource = 120
        let session = URLSession(configuration: config, delegate: redirectDelegate, delegateQueue: nil)
        defer { session.finishTasksAndInvalidate() }

        var request = URLRequest(url: url)
        request.cachePolicy = .reloadIgnoringLocalCacheData
        if !cookieHeader.isEmpty {
            request.setValue(cookieHeader, forHTTPHeaderField: "Cookie")
        }
        if !nativeBridgeToken.isEmpty {
            request.setValue(nativeBridgeToken, forHTTPHeaderField: "X-PMT-Native-Host")
        }

        do {
            let (downloadedURL, response) = try await session.download(for: request)
            guard let http = response as? HTTPURLResponse else {
                try? FileManager.default.removeItem(at: downloadedURL)
                return (nil, "watchtracker-export", "Invalid export response.")
            }
            guard (200..<300).contains(http.statusCode) else {
                try? FileManager.default.removeItem(at: downloadedURL)
                return (nil, "watchtracker-export", "Export request failed (\(http.statusCode)).")
            }
            let attributes = try FileManager.default.attributesOfItem(atPath: downloadedURL.path)
            let size = (attributes[.size] as? NSNumber)?.int64Value ?? 0
            if size <= 0 {
                try? FileManager.default.removeItem(at: downloadedURL)
                return (nil, "watchtracker-export", "The export file was empty.")
            }
            let suggested = parseContentDispositionFilename(
                http.value(forHTTPHeaderField: "Content-Disposition")
            ) ?? response.suggestedFilename
            let safeName = PMTNavigationPolicy.sanitizeFilename(suggested)
            let movedTemp = FileManager.default.temporaryDirectory
                .appendingPathComponent("pmt-export-\(UUID().uuidString)-\(safeName)")
            try FileManager.default.moveItem(at: downloadedURL, to: movedTemp)
            return (movedTemp, safeName, nil)
        } catch {
            return (nil, "watchtracker-export", "Export download failed safely.")
        }
    }

    public static func parseContentDispositionFilename(_ header: String?) -> String? {
        guard let header, !header.isEmpty else { return nil }
        guard let range = header.range(of: #"filename="?([^";]+)"?"#, options: .regularExpression) else {
            return nil
        }
        let matched = String(header[range])
        return matched
            .replacingOccurrences(of: "filename=", with: "")
            .trimmingCharacters(in: CharacterSet(charactersIn: "\" "))
    }
}
