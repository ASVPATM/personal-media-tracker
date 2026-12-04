"""Stage 1 protocol v1 and headless core runtime tests."""

from __future__ import annotations

import io
import json
import os
import threading
import time
from contextlib import suppress
from types import SimpleNamespace

import pytest

from watchtracker import __version__
from watchtracker.desktop_protocol import (
    MAX_FRAME_BYTES,
    PROTOCOL_VERSION,
    ControlChannel,
    PendingRequestRegistry,
    ProtocolError,
    decode_frame,
    encode_frame,
    sanitize_log_frame,
)
from watchtracker.desktop_runtime import SingleInstance, run_native_core


def test_protocol_frame_encoding_validation_and_redaction():
    encoded = encode_frame(
        {
            "protocol": 1,
            "kind": "ready",
            "origin": "http://127.0.0.1:43210",
            "native_bridge_token": "secret-token-value",
        }
    )
    decoded = decode_frame(encoded)
    assert decoded["origin"] == "http://127.0.0.1:43210"
    sanitized = sanitize_log_frame(decoded)
    assert "native_bridge_token" not in sanitized
    assert "secret-token-value" not in json.dumps(sanitized)

    with pytest.raises(ProtocolError) as mismatch:
        decode_frame(json.dumps({"protocol": 99, "kind": "hello"}).encode("utf-8"))
    assert mismatch.value.code == "protocol_mismatch"

    with pytest.raises(ProtocolError) as oversized:
        decode_frame(b"{" + b"a" * MAX_FRAME_BYTES + b"}\n")
    assert oversized.value.code == "frame_too_large"

    with pytest.raises(ProtocolError) as malformed:
        decode_frame(b"not-json\n")
    assert malformed.value.code == "invalid_frame"


def test_pending_request_registry_bounds_duplicates_and_cancellation():
    registry = PendingRequestRegistry(max_pending=2, recent_capacity=8)
    first = registry.begin("req-1", "ping")
    registry.begin("req-2", "ping")

    with pytest.raises(ProtocolError) as duplicate:
        registry.begin("req-1", "ping")
    assert duplicate.value.code == "duplicate_request_id"

    with pytest.raises(ProtocolError) as full:
        registry.begin("req-3", "ping")
    assert full.value.code == "too_many_pending"

    assert registry.cancel("req-1") is True
    assert first.cancelled is True
    registry.finish("req-1")
    registry.finish("req-2")
    assert registry.active_count() == 0


def test_single_instance_preserves_legacy_and_native_core_metadata(settings):
    instance = SingleInstance(settings)
    instance.acquire()
    try:
        instance.publish("http://127.0.0.1:45678", native_window=True)
        assert instance.existing_state() == {
            "url": "http://127.0.0.1:45678",
            "pid": os.getpid(),
            "native_window": True,
        }
        instance.publish(
            "http://127.0.0.1:45678",
            native_window=True,
            host_pid=99999,
            core_pid=os.getpid(),
            role="native_core",
            protocol=1,
            host_kind="macos-swift",
        )
        assert instance.existing_state() == {
            "url": "http://127.0.0.1:45678",
            "pid": 99999,
            "native_window": True,
            "role": "native_core",
            "core_pid": os.getpid(),
            "host_pid": 99999,
            "protocol": 1,
            "host_kind": "macos-swift",
        }
    finally:
        instance.release()


def test_native_core_rejects_protocol_and_version_mismatch_before_db(tmp_path):
    bad_hello = io.BytesIO(
        json.dumps(
            {
                "protocol": 1,
                "kind": "hello",
                "runtime": "pmt-host",
                "version": "0.0.0-mismatch",
            }
        ).encode("utf-8")
        + b"\n"
    )
    out = io.BytesIO()
    data_dir = tmp_path / "isolated-mismatch"

    code = run_native_core(
        data_dir=str(data_dir),
        stdin_stream=bad_hello,
        stdout_stream=out,
        wait_for_http=False,
    )
    assert code == 2
    assert not (data_dir / "watchtracker.sqlite3").exists()
    frames = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]
    assert frames[-1]["kind"] == "error"
    assert frames[-1]["code"] == "version_mismatch"


def test_native_core_handshake_readiness_ping_shutdown_and_eof(tmp_path):
    r_host, w_host = os.pipe()
    r_core, w_core = os.pipe()
    core_in = os.fdopen(r_host, "rb", buffering=0)
    host_out = os.fdopen(w_host, "wb", buffering=0)
    host_in = os.fdopen(r_core, "rb", buffering=0)
    core_out = os.fdopen(w_core, "wb", buffering=0)

    data_dir = tmp_path / "supervised-core"
    exit_codes: list[int] = []

    class FakeController:
        def __init__(self, app, host, port):
            self.app = app
            self.host = host
            self.port = port or 43219
            self.url = f"http://127.0.0.1:{self.port}"
            self.stopped = False

        def start(self, *, wait_for_http: bool = True):
            assert wait_for_http is False

        def stop(self, *, timeout: float = 10.0):
            del timeout
            self.stopped = True

    def runner():
        exit_codes.append(
            run_native_core(
                data_dir=str(data_dir),
                host_kind="macos-swift",
                host_pid=os.getpid(),
                stdin_stream=core_in,
                stdout_stream=core_out,
                controller_factory=FakeController,
                wait_for_http=False,
            )
        )

    thread = threading.Thread(target=runner, daemon=True)
    thread.start()
    try:
        host_channel = ControlChannel(host_in, host_out)
        host_channel.send(
            {
                "protocol": PROTOCOL_VERSION,
                "kind": "hello",
                "runtime": "pmt-host",
                "version": __version__,
                "host_pid": os.getpid(),
                "host_kind": "macos-swift",
            }
        )
        received: list[dict] = []
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            frame = host_channel.read_frame()
            assert frame is not None
            received.append(frame)
            if frame["kind"] == "ready":
                break
        kinds = [item["kind"] for item in received]
        assert kinds[0] == "hello"
        assert "ready" in kinds
        ready = received[-1]
        assert ready["origin"].startswith("http://127.0.0.1:")
        assert len(ready["ui_revision"]) == 16
        assert len(ready["native_bridge_token"]) >= 32
        assert "data_dir" not in json.dumps(ready)

        # Oversized frame returns protocol error without breaking session.
        host_out.write(b"{" + b"x" * MAX_FRAME_BYTES + b"}\n")
        host_out.flush()
        err = host_channel.read_frame()
        assert err is not None and err["kind"] == "error" and err["code"] == "frame_too_large"

        host_channel.send(
            {
                "protocol": PROTOCOL_VERSION,
                "kind": "request",
                "id": "ping-1",
                "method": "ping",
                "params": {},
            }
        )
        pong = host_channel.read_frame()
        assert pong == {
            "protocol": 1,
            "kind": "result",
            "id": "ping-1",
            "ok": True,
            "result": {"pong": True},
        }

        # Duplicate ID is rejected cleanly.
        host_channel.send(
            {
                "protocol": PROTOCOL_VERSION,
                "kind": "request",
                "id": "ping-1",
                "method": "ping",
                "params": {},
            }
        )
        dup = host_channel.read_frame()
        assert (
            dup is not None and dup["kind"] == "error" and dup["code"] == "duplicate_request_id"
        )

        host_channel.send(
            {
                "protocol": PROTOCOL_VERSION,
                "kind": "request",
                "id": "stop-1",
                "method": "shutdown",
                "params": {},
            }
        )
        stopped = host_channel.read_frame()
        assert stopped is not None and stopped["ok"] is True
        thread.join(timeout=5.0)
        assert exit_codes == [0]
        assert (
            not (data_dir / "watchtracker.instance.lock").exists()
            or not SingleInstance(
                SimpleNamespace(
                    resolved_data_dir=data_dir,
                    instance_lock_path=data_dir / "watchtracker.instance.lock",
                    instance_state_path=data_dir / "watchtracker.instance.json",
                )
            ).existing_state()
        )
    finally:
        for stream in (host_out, host_in, core_in, core_out):
            with suppress(OSError):
                stream.close()


def test_native_core_reports_already_running_conflict(tmp_path):
    from watchtracker.config import Settings

    data_dir = tmp_path / "conflict-profile"
    settings = Settings(
        _env_file=None,
        data_dir=data_dir,
        config_dir=data_dir / "config",
        database_path=data_dir / "watchtracker.sqlite3",
        backups_dir=data_dir / "backups",
        cache_dir=data_dir / "cache",
        log_dir=data_dir / "logs",
    )
    existing = SingleInstance(settings)
    existing.acquire()
    existing.publish("http://127.0.0.1:45678", native_window=False)
    try:
        hello = io.BytesIO(
            json.dumps(
                {
                    "protocol": 1,
                    "kind": "hello",
                    "runtime": "pmt-host",
                    "version": __version__,
                }
            ).encode("utf-8")
            + b"\n"
        )
        out = io.BytesIO()
        code = run_native_core(
            data_dir=str(data_dir),
            stdin_stream=hello,
            stdout_stream=out,
            wait_for_http=False,
        )
        assert code == 3
        frames = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]
        assert frames[-1]["kind"] == "error"
        assert frames[-1]["code"] == "already_running"
        assert frames[-1]["details"]["activatable"] is False
    finally:
        existing.release()
