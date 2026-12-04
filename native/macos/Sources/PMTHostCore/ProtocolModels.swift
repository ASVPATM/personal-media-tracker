import Foundation

public enum PMTProtocolConstants {
    public static let protocolVersion = 1
    public static let maxFrameBytes = 64 * 1024
    public static let maxPendingCalls = 64
}

public enum PMTProtocolError: Error, Equatable {
    case frameTooLarge
    case invalidFrame(String)
    case protocolMismatch(Int)
    case versionMismatch(expected: String, actual: String)
    case remoteError(code: String, message: String, details: [String: String])

    public var code: String {
        switch self {
        case .frameTooLarge:
            return "frame_too_large"
        case .invalidFrame:
            return "invalid_frame"
        case .protocolMismatch:
            return "protocol_mismatch"
        case .versionMismatch:
            return "version_mismatch"
        case let .remoteError(code, _, _):
            return code
        }
    }

    public var userMessage: String {
        switch self {
        case .frameTooLarge:
            return "The background helper sent a response that exceeded the frame size limit."
        case let .invalidFrame(detail):
            return detail
        case let .protocolMismatch(version):
            return "Incompatible helper control protocol (\(version))."
        case let .versionMismatch(expected, actual):
            return "Application version mismatch (expected \(expected), found \(actual))."
        case let .remoteError(_, message, _):
            return message
        }
    }
}

public struct PMTHelloFrame: Codable, Equatable, Sendable {
    public let protocolVersion: Int
    public let kind: String
    public let runtime: String
    public let version: String
    public let hostPid: Int32?
    public let hostKind: String?
    public let pid: Int32?

    enum CodingKeys: String, CodingKey {
        case protocolVersion = "protocol"
        case kind
        case runtime
        case version
        case hostPid = "host_pid"
        case hostKind = "host_kind"
        case pid
    }

    public init(
        runtime: String,
        version: String,
        hostPid: Int32? = nil,
        hostKind: String? = nil,
        pid: Int32? = nil
    ) {
        self.protocolVersion = PMTProtocolConstants.protocolVersion
        self.kind = "hello"
        self.runtime = runtime
        self.version = version
        self.hostPid = hostPid
        self.hostKind = hostKind
        self.pid = pid
    }
}

public struct PMTReadyPayload: Equatable, Sendable {
    public let origin: URL
    public let uiRevision: String
    public let profileId: String
    public let nativeBridgeToken: String
    public let accessMode: String
    public let remoteUrl: URL?

    public init(
        origin: URL,
        uiRevision: String,
        profileId: String,
        nativeBridgeToken: String,
        accessMode: String,
        remoteUrl: URL?
    ) {
        self.origin = origin
        self.uiRevision = uiRevision
        self.profileId = profileId
        self.nativeBridgeToken = nativeBridgeToken
        self.accessMode = accessMode
        self.remoteUrl = remoteUrl
    }
}

public enum PMTIncomingFrame: Equatable, Sendable {
    case hello(runtime: String, version: String, pid: Int32?)
    case stage(name: String)
    case ready(PMTReadyPayload)
    case result(id: String, ok: Bool, code: String?, message: String?)
    case error(id: String?, code: String, message: String, details: [String: String])
}

public enum PMTFrameCodec {
    public static func encodeRequest(
        id: String,
        method: String,
        params: [String: String] = [:]
    ) throws -> Data {
        let object: [String: Any] = [
            "protocol": PMTProtocolConstants.protocolVersion,
            "kind": "request",
            "id": id,
            "method": method,
            "params": params,
        ]
        return try encodeJSONObject(object)
    }

    public static func encodeHello(_ frame: PMTHelloFrame) throws -> Data {
        let data = try JSONEncoder().encode(frame)
        var line = data
        line.append(0x0A)
        if line.count > PMTProtocolConstants.maxFrameBytes {
            throw PMTProtocolError.frameTooLarge
        }
        return line
    }

    public static func encodeJSONObject(_ object: [String: Any]) throws -> Data {
        var data = try JSONSerialization.data(withJSONObject: object, options: [.sortedKeys])
        data.append(0x0A)
        if data.count > PMTProtocolConstants.maxFrameBytes {
            throw PMTProtocolError.frameTooLarge
        }
        return data
    }

    public static func decodeLine(_ rawLine: Data) throws -> PMTIncomingFrame {
        if rawLine.count > PMTProtocolConstants.maxFrameBytes {
            throw PMTProtocolError.frameTooLarge
        }
        guard let object = try? JSONSerialization.jsonObject(with: rawLine) as? [String: Any] else {
            throw PMTProtocolError.invalidFrame("Control frame is not a JSON object.")
        }
        guard let proto = object["protocol"] as? Int else {
            throw PMTProtocolError.invalidFrame("Control frame missing protocol version.")
        }
        guard proto == PMTProtocolConstants.protocolVersion else {
            throw PMTProtocolError.protocolMismatch(proto)
        }
        guard let kind = object["kind"] as? String else {
            throw PMTProtocolError.invalidFrame("Control frame missing kind.")
        }

        switch kind {
        case "hello":
            let runtime = object["runtime"] as? String ?? ""
            let version = object["version"] as? String ?? ""
            let pid = (object["pid"] as? NSNumber)?.int32Value
            return .hello(runtime: runtime, version: version, pid: pid)
        case "stage":
            let name = object["name"] as? String ?? "initializing"
            return .stage(name: name)
        case "ready":
            guard
                let originText = object["origin"] as? String,
                let origin = URL(string: originText),
                let uiRevision = object["ui_revision"] as? String,
                !uiRevision.isEmpty,
                let profileId = object["profile_id"] as? String,
                !profileId.isEmpty,
                let bridgeToken = object["native_bridge_token"] as? String,
                !bridgeToken.isEmpty
            else {
                throw PMTProtocolError.invalidFrame("Ready frame missing required fields.")
            }
            let accessMode = object["access_mode"] as? String ?? "local"
            let remoteUrl: URL?
            if let remoteText = object["remote_url"] as? String, !remoteText.isEmpty {
                remoteUrl = URL(string: remoteText)
            } else {
                remoteUrl = nil
            }
            return .ready(
                PMTReadyPayload(
                    origin: origin,
                    uiRevision: uiRevision,
                    profileId: profileId,
                    nativeBridgeToken: bridgeToken,
                    accessMode: accessMode,
                    remoteUrl: remoteUrl
                )
            )
        case "result":
            guard let id = object["id"] as? String, let ok = object["ok"] as? Bool else {
                throw PMTProtocolError.invalidFrame("Result frame missing id or ok.")
            }
            let errObj = object["error"] as? [String: Any]
            return .result(
                id: id,
                ok: ok,
                code: errObj?["code"] as? String,
                message: errObj?["message"] as? String
            )
        case "error":
            let id = object["id"] as? String
            let code = object["code"] as? String ?? "internal_error"
            let message = object["message"] as? String ?? "The desktop helper reported an error."
            var details: [String: String] = [:]
            if let rawDetails = object["details"] as? [String: Any] {
                for (key, value) in rawDetails {
                    if let text = value as? String {
                        details[key] = text
                    } else if let boolVal = value as? Bool {
                        details[key] = boolVal ? "true" : "false"
                    } else if let num = value as? NSNumber {
                        details[key] = num.stringValue
                    }
                }
            }
            return .error(id: id, code: code, message: message, details: details)
        default:
            throw PMTProtocolError.invalidFrame("Unknown control frame kind: \(kind).")
        }
    }
}

public struct PMTLineFramingBuffer: Sendable {
    private var buffer = Data()

    public init() {}

    public mutating func appendAndExtractLines(_ chunk: Data) throws -> [Data] {
        buffer.append(chunk)
        var lines: [Data] = []
        while let newlineIndex = buffer.firstIndex(of: 0x0A) {
            let line = Data(buffer[..<newlineIndex])
            buffer.removeSubrange(...newlineIndex)
            if line.count > PMTProtocolConstants.maxFrameBytes {
                throw PMTProtocolError.frameTooLarge
            }
            if line.contains(where: { $0 != 0x20 && $0 != 0x09 && $0 != 0x0D }) {
                lines.append(line)
            }
        }
        if buffer.count > PMTProtocolConstants.maxFrameBytes {
            buffer.removeAll(keepingCapacity: false)
            throw PMTProtocolError.frameTooLarge
        }
        return lines
    }
}
