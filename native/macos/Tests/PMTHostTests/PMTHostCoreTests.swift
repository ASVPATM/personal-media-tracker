import AppKit
import Foundation
import Testing
@testable import PMTHostCore

@Suite("PMTHostCore Stage 3-4 Unit Tests")
struct PMTHostCoreTests {
    @Test("Protocol framing rejects oversized lines, invalid JSON, and mismatched versions")
    func protocolFramingValidation() throws {
        var framing = PMTLineFramingBuffer()
        let valid = try PMTFrameCodec.encodeRequest(id: "r-1", method: "ping")
        let extracted = try framing.appendAndExtractLines(valid)
        #expect(extracted.count == 1)

        let readyLine = Data(
            """
            {"protocol":1,"kind":"ready","origin":"http://127.0.0.1:43210","ui_revision":"0123456789abcdef","profile_id":"prof1","native_bridge_token":"tok123"}
            """.utf8
        )
        let decoded = try PMTFrameCodec.decodeLine(readyLine)
        guard case let .ready(payload) = decoded else {
            Issue.record("Expected ready frame")
            return
        }
        #expect(payload.origin.absoluteString == "http://127.0.0.1:43210")
        #expect(payload.uiRevision == "0123456789abcdef")

        #expect(throws: PMTProtocolError.protocolMismatch(2)) {
            _ = try PMTFrameCodec.decodeLine(Data(#"{"protocol":2,"kind":"hello"}"#.utf8))
        }

        let tooBig = Data(repeating: 0x41, count: PMTProtocolConstants.maxFrameBytes + 16)
        #expect(throws: PMTProtocolError.frameTooLarge) {
            var buf = PMTLineFramingBuffer()
            _ = try buf.appendAndExtractLines(tooBig)
        }
    }

    @Test("Window appearance math matches Python desktop_window_background")
    func appearanceMathParity() {
        #expect(
            PMTAppearanceMath.resolveBackgroundHex(
                theme: "light",
                customHex: nil,
                backgroundMode: "adaptive",
                backgroundStrength: 16,
                systemDark: false
            ) == "#f4f2ed"
        )
        #expect(
            PMTAppearanceMath.resolveBackgroundHex(
                theme: "dark",
                customHex: nil,
                backgroundMode: "adaptive",
                backgroundStrength: 16,
                systemDark: false
            ) == "#151918"
        )
        #expect(
            PMTAppearanceMath.resolveBackgroundHex(
                theme: "system",
                customHex: nil,
                backgroundMode: "adaptive",
                backgroundStrength: 16,
                systemDark: true
            ) == "#151918"
        )
        #expect(
            PMTAppearanceMath.resolveBackgroundHex(
                theme: "dark",
                customHex: "#345b67",
                backgroundMode: "full",
                backgroundStrength: 16,
                systemDark: true
            ) == "#345b67"
        )
        #expect(
            PMTAppearanceMath.resolveBackgroundHex(
                theme: "light",
                customHex: "#345b67",
                backgroundMode: "adaptive",
                backgroundStrength: 25,
                systemDark: false
            ) == "#c4cccc"
        )
        #expect(
            PMTAppearanceMath.resolveBackgroundHex(
                theme: "dark",
                customHex: "#345b67",
                backgroundMode: "adaptive",
                backgroundStrength: 50,
                systemDark: false
            ) == "#253a40"
        )
    }

    @Test("Window geometry upgrades legacy defaults and clamps to available screen bounds")
    func windowGeometryClamping() {
        let screen = CGRect(x: 0, y: 0, width: 1440, height: 900)
        let upgraded = PMTWindowGeometry.clampedFrame(
            stored: PMTWindowFrame(width: 1180, height: 780, x: 40, y: 40),
            visibleScreens: [screen]
        )
        #expect(upgraded.width == 1360)
        #expect(upgraded.height == 880)

        let offscreen = PMTWindowGeometry.clampedFrame(
            stored: PMTWindowFrame(width: 1200, height: 800, x: 5000, y: -500),
            visibleScreens: [screen]
        )
        #expect(screen.contains(offscreen))
        #expect(offscreen.width >= PMTWindowGeometry.minimumWidth)
        #expect(offscreen.height >= PMTWindowGeometry.minimumHeight)
    }

    @Test("Origin, export URL, external URL, and filename policies fail closed")
    func navigationPolicySecurity() throws {
        let trusted = try #require(URL(string: "http://127.0.0.1:43210"))
        #expect(PMTNavigationPolicy.isSameOrigin(try #require(URL(string: "http://127.0.0.1:43210/api/entries")), trustedOrigin: trusted))
        #expect(!PMTNavigationPolicy.isSameOrigin(try #require(URL(string: "http://127.0.0.1:43211/")), trustedOrigin: trusted))
        #expect(!PMTNavigationPolicy.isSameOrigin(try #require(URL(string: "https://127.0.0.1:43210/")), trustedOrigin: trusted))

        #expect(PMTNavigationPolicy.validatedSameOriginExportURL(pathOrURL: "/api/exports/watch-log.csv", trustedOrigin: trusted) != nil)
        #expect(PMTNavigationPolicy.validatedSameOriginExportURL(pathOrURL: "https://attacker.example/api/exports/watch-log.csv", trustedOrigin: trusted) == nil)
        #expect(PMTNavigationPolicy.validatedSameOriginExportURL(pathOrURL: "/api/entries", trustedOrigin: trusted) == nil)

        #expect(PMTNavigationPolicy.validatedExternalURL("https://github.com/ASVPATM/personal-media-tracker") != nil)
        #expect(PMTNavigationPolicy.validatedExternalURL("mailto:support@example.com") != nil)
        #expect(PMTNavigationPolicy.validatedExternalURL("javascript:alert(1)") == nil)
        #expect(PMTNavigationPolicy.validatedExternalURL("file:///etc/passwd") == nil)

        #expect(PMTNavigationPolicy.sanitizeFilename("../../secret.zip") == "secret.zip")
        #expect(PMTNavigationPolicy.sanitizeFilename("..") == "watchtracker-export")
        #expect(PMTNavigationPolicy.sanitizeFilename("foo/..") == "watchtracker-export")
        #expect(PMTNavigationPolicy.sanitizeFilename(#"..\..\dir\report:1.csv"#) == "report_1.csv")
    }

    @Test("CLI forwarding and runtime directory resolution preserve safety rules")
    func cliAndRuntimeDirectories() {
        let smokeArgs = PMTHostArguments.parse(["--smoke-test", "--data-dir", "/tmp/pmt-test"])
        #expect(smokeArgs.forwardCLIOnly)
        #expect(smokeArgs.smokeTest)
        #expect(smokeArgs.dataDir == "/tmp/pmt-test")

        let backupArgs = PMTHostArguments.parse(["backup"])
        #expect(backupArgs.forwardCLIOnly)

        let normalArgs = PMTHostArguments.parse(["--data-dir", "/tmp/pmt-gui"])
        #expect(!normalArgs.forwardCLIOnly)
        #expect(normalArgs.dataDir == "/tmp/pmt-gui")

        #expect(PMTBundlePaths.resolvedRuntimeDirectory(kind: "../etc", dataDirOverride: nil) == nil)
        let explicitData = PMTBundlePaths.resolvedRuntimeDirectory(kind: "backups", dataDirOverride: "/tmp/pmt-dir")
        #expect(explicitData?.path == "/tmp/pmt-dir/backups")
    }

    @Test("Isolated defaults store does not touch standard defaults and cleans up")
    func isolatedDefaultsCleanup() {
        let store = PMTHostDefaultsStore(isolated: true, profileKey: "test-profile")
        let sample = PMTHostPresentationCache(
            windowFrame: PMTWindowFrame(width: 1360, height: 880, x: 10, y: 10),
            theme: "dark",
            backgroundColorHex: "#151918",
            backgroundMode: "adaptive",
            backgroundStrength: 16
        )
        store.savePresentationCache(sample)
        #expect(store.loadPresentationCache() == sample)
        store.cleanupIfIsolated()
        #expect(store.loadPresentationCache() == nil)
    }

    @Test("Dock icon renders valid 512px PNG/NSImage and rejects invalid hex")
    @MainActor
    func dockIconRendering() {
        let icon = PMTAppearanceController.renderDockIcon(
            size: 512,
            backgroundHex: "#111010",
            textHex: "#24cd09"
        )
        #expect(icon != nil)
        #expect(PMTAppearanceController.renderDockIcon(size: 512, backgroundHex: "black", textHex: "#24cd09") == nil)
    }

    @Test("CoreSupervisor handles ready handshake, ping, clean shutdown, and unexpected exits")
    @MainActor
    func supervisorHandshakeAndFailures() async throws {
        let tempDir = FileManager.default.temporaryDirectory.appendingPathComponent(
            "pmt-supervisor-test-\(UUID().uuidString)",
            isDirectory: true
        )
        try FileManager.default.createDirectory(at: tempDir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: tempDir) }

        let mockHelper = tempDir.appendingPathComponent("mock-helper.sh")
        let script = #"""
        #!/bin/sh
        read -r _hello || exit 1
        printf '%s\n' '{"protocol":1,"kind":"hello","runtime":"pmt-core","version":"3.2.0"}'
        printf '%s\n' '{"protocol":1,"kind":"stage","name":"migrations"}'
        printf '%s\n' '{"protocol":1,"kind":"ready","origin":"http://127.0.0.1:44444","ui_revision":"rev1234","profile_id":"prof1","native_bridge_token":"tok"}'
        while IFS= read -r line; do
          case "$line" in
            *'"method":"ping"'*)
              id=$(printf '%s' "$line" | sed -n 's/.*"id":"\([^"]*\)".*/\1/p')
              printf '{"protocol":1,"kind":"result","id":"%s","ok":true}\n' "$id"
              ;;
            *'"method":"shutdown"'*)
              id=$(printf '%s' "$line" | sed -n 's/.*"id":"\([^"]*\)".*/\1/p')
              printf '{"protocol":1,"kind":"result","id":"%s","ok":true}\n' "$id"
              exit 0
              ;;
          esac
        done
        """#
        try script.write(to: mockHelper, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: mockHelper.path)

        final class DelegateRecorder: PMTCoreSupervisorDelegate {
            var states: [PMTCoreSupervisorState] = []
            @MainActor func supervisor(_ supervisor: PMTCoreSupervisor, didUpdateState state: PMTCoreSupervisorState) {
                states.append(state)
            }
        }

        let recorder = DelegateRecorder()
        let supervisor = PMTCoreSupervisor(
            helperURL: mockHelper,
            expectedVersion: "3.2.0",
            appBundlePath: nil,
            arguments: PMTHostArguments.parse([])
        )
        supervisor.delegate = recorder
        supervisor.start()

        let readyDeadline = Date().addingTimeInterval(3.0)
        while Date() < readyDeadline {
            let readyFound = recorder.states.contains { state in
                if case .ready = state { return true }
                return false
            }
            if readyFound { break }
            try await Task.sleep(nanoseconds: 25_000_000)
        }
        guard case let .ready(readyPayload)? = recorder.states.last else {
            Issue.record("Supervisor did not reach ready state: \(recorder.states)")
            return
        }
        #expect(readyPayload.origin.absoluteString == "http://127.0.0.1:44444")
        #expect(readyPayload.uiRevision == "rev1234")

        let (pingOK, _, _) = await supervisor.sendRequest(id: "ping-1", method: "ping")
        #expect(pingOK)

        let stoppedOK = await supervisor.requestShutdown(timeoutSeconds: 2.0)
        #expect(stoppedOK)

        // Crash-before-ready scenario
        let crashHelper = tempDir.appendingPathComponent("crash-helper.sh")
        try "#!/bin/sh\nexit 17\n".write(to: crashHelper, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: crashHelper.path)

        let crashRecorder = DelegateRecorder()
        let crashSupervisor = PMTCoreSupervisor(
            helperURL: crashHelper,
            expectedVersion: "3.2.0",
            appBundlePath: nil,
            arguments: PMTHostArguments.parse([])
        )
        crashSupervisor.delegate = crashRecorder
        crashSupervisor.start()

        let crashDeadline = Date().addingTimeInterval(3.0)
        while Date() < crashDeadline {
            let failedFound = crashRecorder.states.contains { state in
                if case .failed = state { return true }
                return false
            }
            if failedFound { break }
            try await Task.sleep(nanoseconds: 25_000_000)
        }
        let sawHelperExited = crashRecorder.states.contains { state in
            if case let .failed(code, _) = state { return code == "helper_exited" }
            return false
        }
        #expect(sawHelperExited)
    }

    @available(macOS 13.0, *)
    @Test("Unresponsive shutdown returns, preserves the helper, and can be retried", .timeLimit(.minutes(1)))
    @MainActor
    func supervisorTimeoutCancellationAndRetry() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent("pmt-deadline-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let helper = root.appendingPathComponent("helper.sh")
        try #"""
        #!/bin/sh
        read -r _hello || exit 1
        printf '%s\n' '{"protocol":1,"kind":"hello","runtime":"pmt-core","version":"3.2.0"}'
        printf '%s\n' '{"protocol":1,"kind":"ready","origin":"http://127.0.0.1:44444","ui_revision":"rev1234","profile_id":"prof1","native_bridge_token":"synthetic"}'
        shutdowns=0
        while IFS= read -r line; do
          id=$(printf '%s' "$line" | sed -n 's/.*"id":"\([^"]*\)".*/\1/p')
          case "$line" in
            *'"method":"shutdown"'*)
              shutdowns=$((shutdowns+1))
              if [ "$shutdowns" -gt 1 ]; then
                printf '{"protocol":1,"kind":"result","id":"%s","ok":true}\n' "$id"
                exit 0
              fi
              ;;
            *'"method":"ping"'*)
              printf '{"protocol":1,"kind":"result","id":"%s","ok":true}\n' "$id"
              ;;
          esac
        done
        """#.write(to: helper, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: helper.path)
        let recorder = SupervisorRecorder()
        let supervisor = PMTCoreSupervisor(helperURL: helper, expectedVersion: "3.2.0", appBundlePath: nil, arguments: PMTHostArguments())
        supervisor.delegate = recorder
        supervisor.start()
        try await recorder.waitForReady()

        let requestStart = Date()
        let (_, timeoutCode, _) = await supervisor.sendRequest(id: "ignored", method: "ignore", timeoutSeconds: 0.1)
        #expect(timeoutCode == "timeout")
        #expect(Date().timeIntervalSince(requestStart) < 2)

        let cancelled = Task { await supervisor.sendRequest(id: "cancel-me", method: "ignore", timeoutSeconds: 30) }
        try await Task.sleep(nanoseconds: 30_000_000)
        let (_, duplicateCode, _) = await supervisor.sendRequest(id: "cancel-me", method: "ping")
        #expect(duplicateCode == "duplicate_request_id")
        cancelled.cancel()
        let (_, cancellationCode, _) = await cancelled.value
        #expect(cancellationCode == "cancelled")

        let shutdownStart = Date()
        #expect(await supervisor.requestShutdown(timeoutSeconds: 0.1) == false)
        #expect(Date().timeIntervalSince(shutdownStart) < 2)
        let (stillRunning, _, _) = await supervisor.sendRequest(id: "after-timeout", method: "ping")
        #expect(stillRunning, "A timed-out shutdown must not kill possible database work")
        #expect(await supervisor.requestShutdown(timeoutSeconds: 2))
    }

    @Test("Invalid helper handshake cannot be followed by a trusted ready frame", arguments: [true, false])
    @MainActor
    func supervisorRejectsInvalidHandshake(mismatchedHello: Bool) async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent("pmt-handshake-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let helper = root.appendingPathComponent("helper.sh")
        let hello = mismatchedHello ? #"printf '%s\n' '{"protocol":1,"kind":"hello","runtime":"pmt-core","version":"wrong"}'"# : ":"
        try """
        #!/bin/sh
        read -r _hello || exit 1
        \(hello)
        printf '%s\\n' '{"protocol":1,"kind":"ready","origin":"http://127.0.0.1:44444","ui_revision":"rev1234","profile_id":"prof1","native_bridge_token":"synthetic"}'
        while IFS= read -r line; do :; done
        """.write(to: helper, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: helper.path)
        let recorder = SupervisorRecorder()
        let supervisor = PMTCoreSupervisor(helperURL: helper, expectedVersion: "3.2.0", appBundlePath: nil, arguments: PMTHostArguments())
        supervisor.delegate = recorder
        supervisor.start()
        let deadline = Date().addingTimeInterval(3)
        while !recorder.states.contains(where: { if case .failed = $0 { return true }; return false }), Date() < deadline {
            try await Task.sleep(nanoseconds: 25_000_000)
        }
        #expect(recorder.states.contains { if case .failed = $0 { return true }; return false })
        #expect(await supervisor.requestShutdown(timeoutSeconds: 1))
        #expect(!recorder.states.contains { if case .ready = $0 { return true }; return false })
    }
}

@MainActor
private final class SupervisorRecorder: PMTCoreSupervisorDelegate {
    var states: [PMTCoreSupervisorState] = []

    func supervisor(_ supervisor: PMTCoreSupervisor, didUpdateState state: PMTCoreSupervisorState) {
        states.append(state)
    }

    func waitForReady() async throws {
        let deadline = Date().addingTimeInterval(3)
        while Date() < deadline {
            if states.contains(where: { if case .ready = $0 { return true }; return false }) { return }
            try await Task.sleep(nanoseconds: 25_000_000)
        }
        Issue.record("Helper did not become ready: \(states)")
        throw CocoaError(.coderInvalidValue)
    }
}
