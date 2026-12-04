import Foundation

public enum PMTCoreSupervisorState: Equatable, Sendable {
    case idle
    case starting(stage: String)
    case ready(PMTReadyPayload)
    case alreadyRunning(activatable: Bool, targetPid: Int32?, message: String)
    case failed(code: String, message: String)
    case stopped
}

public protocol PMTCoreSupervisorDelegate: AnyObject {
    @MainActor func supervisor(_ supervisor: PMTCoreSupervisor, didUpdateState state: PMTCoreSupervisorState)
}

public final class PMTCoreSupervisor: @unchecked Sendable {
    public weak var delegate: PMTCoreSupervisorDelegate?

    private let helperURL: URL
    private let expectedVersion: String
    private let appBundlePath: URL?
    private let arguments: PMTHostArguments
    private let additionalEnvironment: [String: String]

    private let ioQueue = DispatchQueue(label: "com.personalmediatracker.host.supervisor")
    private let writeQueue = DispatchQueue(label: "com.personalmediatracker.host.control-writes")
    private let stateLock = NSLock()

    private var process: Process?
    private var stdinPipe: Pipe?
    private var stdoutPipe: Pipe?
    private var stderrPipe: Pipe?
    private var framing = PMTLineFramingBuffer()
    private var stderrRing: [String] = []
    private struct PendingRequest {
        let token: UUID
        let continuation: CheckedContinuation<(Bool, String?, String?), Never>
    }
    private var pendingContinuations: [String: PendingRequest] = [:]
    private var currentState: PMTCoreSupervisorState = .idle
    private var shuttingDown = false
    private var hasLaunched = false
    private var validatedHello = false
    private var protocolFailed = false

    public init(
        helperURL: URL,
        expectedVersion: String,
        appBundlePath: URL?,
        arguments: PMTHostArguments,
        additionalEnvironment: [String: String] = [:]
    ) {
        self.helperURL = helperURL
        self.expectedVersion = expectedVersion
        self.appBundlePath = appBundlePath
        self.arguments = arguments
        self.additionalEnvironment = additionalEnvironment
    }

    public func recentDiagnosticLines() -> [String] {
        stateLock.lock()
        defer { stateLock.unlock() }
        return stderrRing
    }

    public func start() {
        ioQueue.async { [weak self] in
            self?.launchOnQueue()
        }
    }

    private func beginShutdown() -> (alreadyShuttingDown: Bool, activeProcess: Process?) {
        stateLock.lock()
        defer { stateLock.unlock() }
        if shuttingDown {
            return (true, nil)
        }
        shuttingDown = true
        return (false, process)
    }

    public func requestShutdown(timeoutSeconds: TimeInterval = 10.0) async -> Bool {
        // Serialize with a queued launch, so Quit during startup cannot leave
        // a helper starting after the host has already reported it stopped.
        let (alreadyShuttingDown, activeProcess) = await withCheckedContinuation { continuation in
            ioQueue.async { continuation.resume(returning: self.beginShutdown()) }
        }
        if alreadyShuttingDown {
            return false
        }

        guard let activeProcess, activeProcess.isRunning else {
            cleanupProcessHandles()
            failAllPending()
            publishState(.stopped)
            return true
        }

        let (ok, _, _) = await sendRequest(
            id: "shutdown-\(UUID().uuidString)", method: "shutdown", timeoutSeconds: timeoutSeconds
        )

        if !ok && activeProcess.isRunning {
            // Do not terminate an unresponsive helper: it may still be migrating
            // or backing up the library. Keep ownership and let the user retry.
            reportShutdownIncomplete()
            return false
        }

        if activeProcess.isRunning {
            let exitWaitDeadline = Date().addingTimeInterval(2.0)
            while activeProcess.isRunning && Date() < exitWaitDeadline {
                try? await Task.sleep(nanoseconds: 25_000_000)
            }
            if activeProcess.isRunning {
                // Only signal after the helper acknowledged completion of its
                // shutdown work. Never kill an unacknowledged database operation.
                activeProcess.terminate()
                let terminationDeadline = Date().addingTimeInterval(2.0)
                while activeProcess.isRunning && Date() < terminationDeadline {
                    try? await Task.sleep(nanoseconds: 25_000_000)
                }
                if activeProcess.isRunning {
                    reportShutdownIncomplete()
                    return false
                }
            }
        }
        cleanupProcessHandles()
        failAllPending()
        publishState(.stopped)
        return true
    }

    private func reportShutdownIncomplete() {
        stateLock.lock()
        shuttingDown = false
        stateLock.unlock()
        publishState(.failed(
            code: "shutdown_incomplete",
            message: "PMT is still finishing background work. Your library remains open; wait a moment and try again."
        ))
    }

    public func requestPrepareUpdateInstall() async -> (Bool, String?, String?) {
        return await sendRequest(id: "update-\(UUID().uuidString)", method: "prepare_update_install", timeoutSeconds: 30)
    }

    public func sendRequest(id: String, method: String, params: [String: String] = [:], timeoutSeconds: TimeInterval = 10.0) async -> (Bool, String?, String?) {
        let data: Data
        do {
            data = try PMTFrameCodec.encodeRequest(id: id, method: method, params: params)
        } catch {
            return (false, "invalid_request", "Could not encode helper request.")
        }

        let token = UUID()
        return await withTaskCancellationHandler {
            await withCheckedContinuation { continuation in
                stateLock.lock()
                if Task.isCancelled {
                    stateLock.unlock()
                    continuation.resume(returning: (false, "cancelled", "Helper request cancelled."))
                    return
                }
                let writeHandle = stdinPipe?.fileHandleForWriting
                let isRunning = process?.isRunning ?? false
                if !isRunning || writeHandle == nil {
                    stateLock.unlock()
                    continuation.resume(returning: (false, "not_running", "Core helper is not running."))
                    return
                }
                if pendingContinuations[id] != nil {
                    stateLock.unlock()
                    continuation.resume(returning: (false, "duplicate_request_id", "Request ID is already pending."))
                    return
                }
                if pendingContinuations.count >= PMTProtocolConstants.maxPendingCalls {
                    stateLock.unlock()
                    continuation.resume(returning: (false, "too_many_pending", "Too many pending host requests."))
                    return
                }
                pendingContinuations[id] = PendingRequest(token: token, continuation: continuation)
                stateLock.unlock()

                // The deadline must run independently of pipe writes. A helper
                // which stops reading must not block its own timeout callback.
                DispatchQueue.global().asyncAfter(deadline: .now() + max(0.01, timeoutSeconds)) { [weak self] in
                    self?.resolvePending(id: id, token: token, ok: false, code: "timeout", message: "The background helper did not respond in time.")
                }
                writeQueue.async { [weak self] in
                    guard let self else { return }
                    self.stateLock.lock()
                    let isPending = self.pendingContinuations[id]?.token == token
                    self.stateLock.unlock()
                    guard isPending else { return }
                    do {
                        try writeHandle?.write(contentsOf: data)
                    } catch {
                        self.resolvePending(id: id, token: token, ok: false, code: "write_failed", message: "Control pipe write failed.")
                    }
                }
            }
        } onCancel: {
            self.resolvePending(id: id, token: token, ok: false, code: "cancelled", message: "Helper request cancelled.")
        }
    }

    private func launchOnQueue() {
        stateLock.lock()
        guard !hasLaunched, !shuttingDown else {
            stateLock.unlock()
            return
        }
        hasLaunched = true
        stateLock.unlock()
        publishState(.starting(stage: "initializing"))

        let proc = Process()
        proc.executableURL = helperURL
        var args = [
            "--native-core",
            "--expected-version", expectedVersion,
            "--host-kind", "macos-swift",
            "--host-pid", String(ProcessInfo.processInfo.processIdentifier),
        ]
        if let appBundlePath {
            args += ["--packaged", "--bundle-path", appBundlePath.path]
        }
        if let dataDir = arguments.dataDir, !dataDir.isEmpty {
            args += ["--data-dir", dataDir]
        }
        if let host = arguments.host, !host.isEmpty {
            args += ["--host", host]
        }
        if let port = arguments.port {
            args += ["--port", String(port)]
        }
        proc.arguments = args

        var env = ProcessInfo.processInfo.environment
        if appBundlePath != nil {
            env["WATCHTRACKER_PACKAGED"] = "1"
        }
        for (key, value) in additionalEnvironment {
            env[key] = value
        }
        proc.environment = env

        let inPipe = Pipe()
        let outPipe = Pipe()
        let errPipe = Pipe()
        proc.standardInput = inPipe
        proc.standardOutput = outPipe
        proc.standardError = errPipe

        stateLock.lock()
        self.process = proc
        self.stdinPipe = inPipe
        self.stdoutPipe = outPipe
        self.stderrPipe = errPipe
        self.shuttingDown = false
        self.framing = PMTLineFramingBuffer()
        stateLock.unlock()

        outPipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let chunk = handle.availableData
            if chunk.isEmpty {
                handle.readabilityHandler = nil
                return
            }
            self?.ioQueue.async {
                self?.consumeStdout(chunk)
            }
        }

        errPipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let chunk = handle.availableData
            if chunk.isEmpty {
                handle.readabilityHandler = nil
                return
            }
            self?.ioQueue.async {
                self?.consumeStderr(chunk)
            }
        }

        proc.terminationHandler = { [weak self] finished in
            self?.ioQueue.async {
                self?.handleTermination(status: finished.terminationStatus)
            }
        }

        do {
            try proc.run()
            let hello = PMTHelloFrame(
                runtime: "pmt-host",
                version: expectedVersion,
                hostPid: ProcessInfo.processInfo.processIdentifier,
                hostKind: "macos-swift"
            )
            let helloData = try PMTFrameCodec.encodeHello(hello)
            try inPipe.fileHandleForWriting.write(contentsOf: helloData)
        } catch {
            cleanupProcessHandles()
            publishState(.failed(code: "launch_failed", message: "Personal Media Tracker could not launch its background helper."))
        }
    }

    private func consumeStdout(_ chunk: Data) {
        guard !protocolFailed else { return }
        do {
            let lines = try framing.appendAndExtractLines(chunk)
            for line in lines {
                guard !protocolFailed else { return }
                let frame = try PMTFrameCodec.decodeLine(line)
                handleFrame(frame)
            }
        } catch let error as PMTProtocolError {
            rejectProtocol(code: error.code, message: error.userMessage)
        } catch {
            rejectProtocol(code: "invalid_frame", message: "The helper control stream failed validation.")
        }
    }

    private func consumeStderr(_ chunk: Data) {
        guard let text = String(data: chunk, encoding: .utf8) else { return }
        let lines = text.split(whereSeparator: \.isNewline).map { String($0.prefix(300)) }
        stateLock.lock()
        stderrRing.append(contentsOf: lines)
        if stderrRing.count > 40 {
            stderrRing.removeFirst(stderrRing.count - 40)
        }
        stateLock.unlock()
    }

    private func handleFrame(_ frame: PMTIncomingFrame) {
        switch frame {
        case let .hello(runtime, version, _):
            guard runtime == "pmt-core", version == expectedVersion, !validatedHello else {
                rejectProtocol(code: "version_mismatch", message: "The bundled helper did not match this application.")
                return
            }
            validatedHello = true
        case let .stage(name):
            guard validatedHello else {
                rejectProtocol(code: "invalid_frame", message: "The helper did not complete its startup handshake.")
                return
            }
            publishState(.starting(stage: name))
        case let .ready(payload):
            guard validatedHello else {
                rejectProtocol(code: "invalid_frame", message: "The helper did not complete its startup handshake.")
                return
            }
            publishState(.ready(payload))
        case let .result(id, ok, code, message):
            resolvePending(id: id, ok: ok, code: code, message: message)
        case let .error(id, code, message, details):
            if let id {
                resolvePending(id: id, ok: false, code: code, message: message)
                return
            }
            if code == "already_running" {
                let activatable = details["activatable"] == "true"
                let targetPid = details["target_pid"].flatMap(Int32.init)
                publishState(.alreadyRunning(activatable: activatable, targetPid: targetPid, message: message))
            } else {
                publishState(.failed(code: code, message: message))
            }
        }
    }

    private func rejectProtocol(code: String, message: String) {
        protocolFailed = true
        publishState(.failed(code: code, message: message))
        failAllPending()
        // EOF requests graceful cleanup; do not trust further ready frames.
        try? stdinPipe?.fileHandleForWriting.close()
    }

    private func handleTermination(status: Int32) {
        cleanupProcessHandles()
        failAllPending()
        stateLock.lock()
        let wasShuttingDown = shuttingDown
        let state = currentState
        stateLock.unlock()
        if wasShuttingDown {
            publishState(.stopped)
            return
        }
        switch state {
        case .alreadyRunning, .failed, .stopped:
            break
        case .idle, .starting, .ready:
            publishState(
                .failed(
                    code: "helper_exited",
                    message: "The local Personal Media Tracker helper exited unexpectedly (status \(status))."
                )
            )
        }
    }

    private func resolvePending(id: String, token: UUID? = nil, ok: Bool, code: String?, message: String?) {
        stateLock.lock()
        if let token, pendingContinuations[id]?.token != token {
            stateLock.unlock()
            return
        }
        let request = pendingContinuations.removeValue(forKey: id)
        stateLock.unlock()
        request?.continuation.resume(returning: (ok, code, message))
    }

    private func failAllPending() {
        stateLock.lock()
        let pending = pendingContinuations
        pendingContinuations.removeAll()
        stateLock.unlock()
        for request in pending.values {
            request.continuation.resume(returning: (false, "terminated", "Helper process exited."))
        }
    }

    private func cleanupProcessHandles() {
        stateLock.lock()
        let inPipe = stdinPipe
        let outPipe = stdoutPipe
        let errPipe = stderrPipe
        stdinPipe = nil
        stdoutPipe = nil
        stderrPipe = nil
        process = nil
        stateLock.unlock()

        outPipe?.fileHandleForReading.readabilityHandler = nil
        errPipe?.fileHandleForReading.readabilityHandler = nil
        try? inPipe?.fileHandleForWriting.close()
        try? outPipe?.fileHandleForReading.close()
        try? errPipe?.fileHandleForReading.close()
    }

    private func publishState(_ next: PMTCoreSupervisorState) {
        stateLock.lock()
        currentState = next
        stateLock.unlock()
        DispatchQueue.main.async { [weak self] in
            guard let self else { return }
            self.delegate?.supervisor(self, didUpdateState: next)
        }
    }
}
