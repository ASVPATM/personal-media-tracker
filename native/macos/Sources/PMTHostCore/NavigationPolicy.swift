import Foundation

public enum PMTNavigationPolicy {
    public static let allowedBridgeMethods: Set<String> = [
        "getCapabilities",
        "setWindowAppearance",
        "setApplicationIcon",
        "saveExport",
        "openExternal",
        "revealFolder",
        "installPreparedUpdate",
    ]

    public static let allowedFolderKinds: Set<String> = ["data", "backups", "logs"]

    public static func isSameOrigin(_ candidate: URL, trustedOrigin: URL) -> Bool {
        guard
            let cScheme = candidate.scheme?.lowercased(),
            let tScheme = trustedOrigin.scheme?.lowercased(),
            cScheme == tScheme,
            let cHost = normalizedHost(candidate.host),
            let tHost = normalizedHost(trustedOrigin.host),
            cHost == tHost
        else {
            return false
        }
        let defaultPort = tScheme == "https" ? 443 : 80
        return (candidate.port ?? defaultPort) == (trustedOrigin.port ?? defaultPort)
    }

    public static func validatedSameOriginExportURL(
        pathOrURL: String,
        trustedOrigin: URL
    ) -> URL? {
        guard let resolved = URL(string: pathOrURL, relativeTo: trustedOrigin)?.absoluteURL else {
            return nil
        }
        guard isSameOrigin(resolved, trustedOrigin: trustedOrigin) else {
            return nil
        }
        guard resolved.path.hasPrefix("/api/exports/") else {
            return nil
        }
        return resolved
    }

    public static func validatedExternalURL(_ raw: String) -> URL? {
        guard let url = URL(string: raw), let scheme = url.scheme?.lowercased() else {
            return nil
        }
        guard scheme == "https" || scheme == "mailto" else {
            return nil
        }
        if scheme == "https" && (url.host ?? "").isEmpty {
            return nil
        }
        return url
    }

    public static func sanitizeFilename(_ suggested: String?) -> String {
        let raw = (suggested ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard !raw.isEmpty else {
            return "watchtracker-export"
        }
        let parts = raw.split(whereSeparator: { $0 == "/" || $0 == "\\" }).map(String.init)
        guard let last = parts.last else {
            return "watchtracker-export"
        }
        let cleaned = last
            .replacingOccurrences(of: "\0", with: "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        if cleaned.isEmpty || cleaned == "." || cleaned == ".." {
            return "watchtracker-export"
        }
        return cleaned.replacingOccurrences(of: ":", with: "_")
    }

    private static func normalizedHost(_ host: String?) -> String? {
        guard let host = host?.trimmingCharacters(in: .whitespacesAndNewlines), !host.isEmpty else {
            return nil
        }
        return host.trimmingCharacters(in: CharacterSet(charactersIn: "[]")).lowercased()
    }
}
