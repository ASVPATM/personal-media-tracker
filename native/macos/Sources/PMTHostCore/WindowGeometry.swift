import AppKit
import Foundation

public struct PMTWindowFrame: Codable, Equatable, Sendable {
    public var width: CGFloat
    public var height: CGFloat
    public var x: CGFloat?
    public var y: CGFloat?

    public init(width: CGFloat, height: CGFloat, x: CGFloat? = nil, y: CGFloat? = nil) {
        self.width = width
        self.height = height
        self.x = x
        self.y = y
    }
}

public enum PMTWindowGeometry {
    public static let defaultWidth: CGFloat = 1360
    public static let defaultHeight: CGFloat = 880
    public static let legacyWidth: CGFloat = 1180
    public static let legacyHeight: CGFloat = 780
    public static let minimumWidth: CGFloat = 760
    public static let minimumHeight: CGFloat = 560

    public static func resolvedDimension(_ value: CGFloat?, axisDefault: CGFloat, legacy: CGFloat, minimum: CGFloat) -> CGFloat {
        guard let raw = value, raw.isFinite else { return axisDefault }
        if abs(raw - legacy) < 0.5 { return axisDefault }
        return max(raw, minimum)
    }

    public static func clampedFrame(
        stored: PMTWindowFrame?,
        visibleScreens: [CGRect]
    ) -> CGRect {
        let width = resolvedDimension(
            stored?.width,
            axisDefault: defaultWidth,
            legacy: legacyWidth,
            minimum: minimumWidth
        )
        let height = resolvedDimension(
            stored?.height,
            axisDefault: defaultHeight,
            legacy: legacyHeight,
            minimum: minimumHeight
        )
        let targetScreen = selectScreen(for: stored, visibleScreens: visibleScreens)
        guard let screen = targetScreen else {
            return CGRect(x: stored?.x ?? 120, y: stored?.y ?? 120, width: width, height: height)
        }

        let clampedWidth = min(width, max(minimumWidth, screen.width))
        let clampedHeight = min(height, max(minimumHeight, screen.height))
        let originX: CGFloat
        let originY: CGFloat
        if let sx = stored?.x, let sy = stored?.y, sx.isFinite, sy.isFinite {
            let maxX = max(screen.minX, screen.maxX - clampedWidth)
            let maxY = max(screen.minY, screen.maxY - clampedHeight)
            originX = min(max(sx, screen.minX), maxX)
            originY = min(max(sy, screen.minY), maxY)
        } else {
            originX = screen.minX + max(0, (screen.width - clampedWidth) / 2.0)
            originY = screen.minY + max(0, (screen.height - clampedHeight) / 2.0)
        }
        return CGRect(x: originX, y: originY, width: clampedWidth, height: clampedHeight)
    }

    private static func selectScreen(for stored: PMTWindowFrame?, visibleScreens: [CGRect]) -> CGRect? {
        guard !visibleScreens.isEmpty else { return nil }
        if let sx = stored?.x, let sy = stored?.y {
            let probe = CGRect(
                x: sx,
                y: sy,
                width: stored?.width ?? defaultWidth,
                height: stored?.height ?? defaultHeight
            )
            let best = visibleScreens.max { lhs, rhs in
                let li = lhs.intersection(probe)
                let ri = rhs.intersection(probe)
                let lArea = li.isNull ? 0 : li.width * li.height
                let rArea = ri.isNull ? 0 : ri.width * ri.height
                return lArea < rArea
            }
            if let best, !best.intersection(probe).isNull {
                return best
            }
        }
        return visibleScreens.first
    }
}

public struct PMTHostPresentationCache: Codable, Equatable, Sendable {
    public var windowFrame: PMTWindowFrame?
    public var theme: String
    public var backgroundColorHex: String
    public var backgroundMode: String
    public var backgroundStrength: Double

    public init(
        windowFrame: PMTWindowFrame? = nil,
        theme: String = "system",
        backgroundColorHex: String = "#151918",
        backgroundMode: String = "adaptive",
        backgroundStrength: Double = 16
    ) {
        self.windowFrame = windowFrame
        self.theme = theme
        self.backgroundColorHex = backgroundColorHex
        self.backgroundMode = backgroundMode
        self.backgroundStrength = backgroundStrength
    }
}

public final class PMTHostDefaultsStore {
    private let defaults: UserDefaults
    private let suiteName: String?
    private let keyPrefix: String

    public init(isolated: Bool, profileKey: String = "default") {
        let sanitized = profileKey.filter { $0.isLetter || $0.isNumber || $0 == "-" || $0 == "_" }
        let suffix = sanitized.isEmpty ? "default" : sanitized
        if isolated {
            let name = "com.personalmediatracker.host.isolated.\(UUID().uuidString)"
            self.suiteName = name
            self.defaults = UserDefaults(suiteName: name) ?? .standard
            self.defaults.removePersistentDomain(forName: name)
        } else {
            self.suiteName = nil
            self.defaults = .standard
        }
        self.keyPrefix = "pmt.host.\(suffix)."
    }

    public func loadPresentationCache() -> PMTHostPresentationCache? {
        guard let data = defaults.data(forKey: keyPrefix + "presentationCache") else {
            return nil
        }
        return try? JSONDecoder().decode(PMTHostPresentationCache.self, from: data)
    }

    public func savePresentationCache(_ cache: PMTHostPresentationCache) {
        guard let data = try? JSONEncoder().encode(cache) else { return }
        defaults.set(data, forKey: keyPrefix + "presentationCache")
    }

    public func cleanupIfIsolated() {
        if let suiteName {
            defaults.removePersistentDomain(forName: suiteName)
        }
    }
}
