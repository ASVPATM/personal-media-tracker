import AppKit
import CoreGraphics
import Foundation

public struct PMTResolvedAppearance: Equatable, Sendable {
    public let theme: String
    public let backgroundColorHex: String
    public let backgroundMode: String
    public let backgroundStrength: Double

    public init(
        theme: String = "system",
        backgroundColorHex: String? = nil,
        backgroundMode: String = "adaptive",
        backgroundStrength: Double = 16,
        systemDark: Bool = false
    ) {
        self.theme = ["system", "light", "dark"].contains(theme) ? theme : "system"
        self.backgroundMode = backgroundMode == "full" ? "full" : "adaptive"
        self.backgroundStrength = min(100, max(0, backgroundStrength))
        self.backgroundColorHex = PMTAppearanceMath.resolveBackgroundHex(
            theme: self.theme,
            customHex: backgroundColorHex,
            backgroundMode: self.backgroundMode,
            backgroundStrength: self.backgroundStrength,
            systemDark: systemDark
        )
    }
}

public enum PMTAppearanceMath {
    public static let defaultIconBackground = "#111010"
    public static let defaultIconText = "#24cd09"

    public static func isValidHexColor(_ value: String) -> Bool {
        guard value.count == 7, value.hasPrefix("#") else { return false }
        return value.dropFirst().allSatisfy { ch in
            ("0"..."9").contains(ch) || ("a"..."f").contains(ch) || ("A"..."F").contains(ch)
        }
    }

    public static func rgbChannels(fromHex value: String) -> (Int, Int, Int)? {
        guard isValidHexColor(value) else { return nil }
        let hex = String(value.dropFirst())
        guard
            let r = Int(hex.prefix(2), radix: 16),
            let g = Int(hex.dropFirst(2).prefix(2), radix: 16),
            let b = Int(hex.dropFirst(4).prefix(2), radix: 16)
        else { return nil }
        return (r, g, b)
    }

    public static func sRGBColor(fromHex value: String) -> NSColor? {
        guard let (r, g, b) = rgbChannels(fromHex: value) else { return nil }
        return NSColor(
            srgbRed: CGFloat(r) / 255.0,
            green: CGFloat(g) / 255.0,
            blue: CGFloat(b) / 255.0,
            alpha: 1.0
        )
    }

    /// Exact parity port of Python `desktop_window_background`.
    public static func resolveBackgroundHex(
        theme: String?,
        customHex: String?,
        backgroundMode: String?,
        backgroundStrength: Double?,
        systemDark: Bool
    ) -> String {
        let useDark = theme == "dark" || (theme != "light" && systemDark)
        let baseHex = useDark ? "#151918" : "#f4f2ed"
        guard
            let custom = customHex,
            let customChannels = rgbChannels(fromHex: custom),
            let baseChannels = rgbChannels(fromHex: baseHex)
        else {
            return baseHex
        }
        if backgroundMode == "full" {
            return custom.lowercased()
        }
        let strength = min(100.0, max(0.0, backgroundStrength ?? 16.0))
        let ratio = strength / 100.0
        let r = Int(Double(customChannels.0) * ratio + Double(baseChannels.0) * (1.0 - ratio) + 0.5)
        let g = Int(Double(customChannels.1) * ratio + Double(baseChannels.1) * (1.0 - ratio) + 0.5)
        let b = Int(Double(customChannels.2) * ratio + Double(baseChannels.2) * (1.0 - ratio) + 0.5)
        return String(format: "#%02x%02x%02x", r, g, b)
    }
}

@MainActor
public enum PMTAppearanceController {
    public static func prefersDarkAppearance() -> Bool {
        let match = NSApplication.shared.effectiveAppearance.bestMatch(from: [.aqua, .darkAqua])
        return match == .darkAqua
    }

    public static func applyTitlebar(
        to window: NSWindow,
        backgroundHex: String,
        theme: String = "system"
    ) -> Bool {
        guard let color = PMTAppearanceMath.sRGBColor(fromHex: backgroundHex) else {
            return false
        }
        window.styleMask.insert(.fullSizeContentView)
        window.titlebarAppearsTransparent = true
        window.titleVisibility = .hidden
        window.backgroundColor = color
        window.isOpaque = true
        window.isMovableByWindowBackground = false
        window.titlebarSeparatorStyle = .none
        if theme == "dark" {
            window.appearance = NSAppearance(named: .darkAqua)
        } else if theme == "light" {
            window.appearance = NSAppearance(named: .aqua)
        } else {
            window.appearance = nil
        }
        return true
    }

    public static func renderDockIcon(
        size: CGFloat = 512,
        backgroundHex: String,
        textHex: String
    ) -> NSImage? {
        guard
            size >= 16,
            let bgColor = PMTAppearanceMath.sRGBColor(fromHex: backgroundHex),
            let fgColor = PMTAppearanceMath.sRGBColor(fromHex: textHex)
        else {
            return nil
        }
        let image = NSImage(size: NSSize(width: size, height: size))
        image.lockFocus()
        defer { image.unlockFocus() }

        let scale = size / 1024.0
        let margin = round(36.0 * scale)
        let radius = round(222.0 * scale)
        let rect = NSRect(
            x: margin,
            y: margin,
            width: size - margin * 2.0,
            height: size - margin * 2.0
        )
        let path = NSBezierPath(roundedRect: rect, xRadius: radius, yRadius: radius)
        bgColor.setFill()
        path.fill()

        let fontSize = round(238.0 * scale)
        let font = NSFont.systemFont(ofSize: fontSize, weight: .bold)
        let attrs: [NSAttributedString.Key: Any] = [
            .font: font,
            .foregroundColor: fgColor,
        ]
        let text = NSAttributedString(string: "PMT", attributes: attrs)
        let bounds = text.size()
        let drawPoint = NSPoint(
            x: (size - bounds.width) / 2.0,
            y: (size - bounds.height) / 2.0
        )
        text.draw(at: drawPoint)
        return image
    }

    public static func applyDockIcon(backgroundHex: String, textHex: String) -> Bool {
        guard let image = renderDockIcon(size: 512, backgroundHex: backgroundHex, textHex: textHex) else {
            return false
        }
        NSApplication.shared.applicationIconImage = image
        return true
    }
}
