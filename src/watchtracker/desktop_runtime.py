"""Headless desktop core runtime, instance ownership, and supervised host lifecycle."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import secrets
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any, BinaryIO
from urllib.parse import urlencode, urlsplit

import uvicorn
from filelock import FileLock, Timeout

from watchtracker import __version__
from watchtracker.config import Settings
from watchtracker.desktop_protocol import (
    PROTOCOL_VERSION,
    ControlChannel,
    PendingRequestRegistry,
    ProtocolError,
    sanitize_log_frame,
)
from watchtracker.frontend import frontend_url, load_frontend
from watchtracker.remote_client import RemoteClientError, RemoteDeviceClient, RemoteProfileStore
from watchtracker.tailscale_access import TailscaleAccessError, TailscaleAccessManager

logger = logging.getLogger(__name__)

DEFAULT_DESKTOP_WINDOW_WIDTH = 1360
DEFAULT_DESKTOP_WINDOW_HEIGHT = 880
LEGACY_DESKTOP_WINDOW_SIZE = {"width": 1180, "height": 780}
MINIMUM_DESKTOP_WINDOW_SIZE = {"width": 760, "height": 560}
DEFAULT_HANDSHAKE_TIMEOUT_SECONDS = 10.0


class LauncherError(RuntimeError):
    pass


def regular_desktop_settings(settings: Settings, *, command: str) -> Settings:
    """Keep the packaged desktop artifact a client even with legacy server.env state."""
    if not settings.packaged or settings.access_mode != "server":
        return settings
    if command == "server":
        raise LauncherError(
            "The regular desktop package cannot host PMT Server. Use the separate "
            "PMT Server Setup Beta package."
        )
    logger.warning(
        "Ignoring legacy server mode in the regular desktop package; opening local client mode."
    )
    return settings.model_copy(
        update={
            "access_mode": "local",
            "host": "127.0.0.1",
            "public_base_url": None,
            "application_secret": None,
            "server_bootstrap_token": None,
            "trusted_hosts": "",
            "trusted_proxy_ips": "",
        }
    )


def bind_server_socket(host: str, port: int) -> socket.socket:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    server_socket = socket.socket(family, socket.SOCK_STREAM)
    server_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        server_socket.bind((host, port))
        server_socket.listen(128)
        server_socket.set_inheritable(True)
    except OSError as exc:
        server_socket.close()
        requested = f"port {port}" if port else "a local port"
        raise LauncherError(f"Personal Media Tracker could not use {requested}.") from exc
    return server_socket


def socket_port(server_socket: socket.socket) -> int:
    return int(server_socket.getsockname()[1])


def wait_for_health(url: str, *, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"{url}/health", timeout=0.5) as response:
                if response.status == 200:
                    return
        except Exception as exc:
            last_error = exc
        time.sleep(0.05)
    raise LauncherError(
        "The local application server did not become ready. Open the logs folder for details."
    ) from last_error


class ServerController:
    """Supervise an embedded Uvicorn instance bound to an owned socket."""

    def __init__(self, app, host: str, port: int):
        self.app = app
        self.host = host
        self.socket = bind_server_socket(host, port)
        self.port = socket_port(self.socket)
        if host == "0.0.0.0":
            display_host = "127.0.0.1"
        elif host in {"::", "::1"}:
            display_host = "[::1]"
        else:
            display_host = host
        self.url = f"http://{display_host}:{self.port}"
        self.server = uvicorn.Server(
            uvicorn.Config(
                app,
                host=host,
                port=self.port,
                log_config=None,
                access_log=False,
                server_header=False,
            )
        )
        self._startup_error: BaseException | None = None
        self.thread = threading.Thread(
            target=self._run_server,
            name="watchtracker-local-server",
            daemon=True,
        )

    def _run_server(self) -> None:
        try:
            self.server.run(sockets=[self.socket])
        except BaseException as exc:  # noqa: BLE001
            self._startup_error = exc

    def start(self, *, timeout: float = 20.0, wait_for_http: bool = True) -> None:
        self.thread.start()
        if wait_for_http:
            wait_for_health(self.url, timeout=timeout)
        else:
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if self._startup_error is not None:
                    raise self._startup_error
                if self.server.started:
                    return
                if not self.thread.is_alive():
                    raise LauncherError("The local application server exited during startup.")
                time.sleep(0.01)
            raise LauncherError(
                "The local application server did not become ready. Open the logs folder for details."
            )

    def stop(self, *, timeout: float = 10.0) -> None:
        self.server.should_exit = True
        if self.thread.is_alive():
            self.thread.join(timeout)
        with suppress(OSError):
            self.socket.close()
        if self.thread.is_alive():
            raise LauncherError("The local application server did not stop cleanly.")


class SingleInstance:
    """Profile-scoped single-instance file lock and published UI/core metadata."""

    def __init__(self, settings: Settings):
        settings.resolved_data_dir.mkdir(parents=True, exist_ok=True)
        self.lock = FileLock(settings.instance_lock_path)
        self.state_path = settings.instance_state_path

    def acquire(self) -> None:
        try:
            self.lock.acquire(timeout=0)
        except Timeout as exc:
            raise LauncherError("Personal Media Tracker is already running.") from exc

    def publish(
        self,
        url: str,
        *,
        native_window: bool = False,
        host_pid: int | None = None,
        core_pid: int | None = None,
        role: str = "standalone",
        protocol: int | None = None,
        host_kind: str | None = None,
    ) -> None:
        effective_pid = (
            host_pid
            if (native_window and isinstance(host_pid, int) and host_pid > 1)
            else os.getpid()
        )
        payload: dict[str, Any] = {
            "url": url,
            "pid": effective_pid,
            "native_window": native_window,
        }
        if role != "standalone" or host_pid is not None or protocol is not None:
            payload["role"] = role
            payload["core_pid"] = core_pid or os.getpid()
            if host_pid is not None:
                payload["host_pid"] = host_pid
            if protocol is not None:
                payload["protocol"] = protocol
            if host_kind is not None:
                payload["host_kind"] = host_kind

        temporary = self.state_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(payload), encoding="utf-8")
        os.replace(temporary, self.state_path)
        if os.name != "nt":
            self.state_path.chmod(0o600)

    def existing_state(self) -> dict[str, Any] | None:
        try:
            value = json.loads(self.state_path.read_text(encoding="utf-8"))
            url = str(value.get("url") or "")
            parsed = urlsplit(url)
            pid = int(value.get("pid") or 0)
            if (
                parsed.scheme == "http"
                and parsed.hostname in {"127.0.0.1", "::1", "localhost"}
                and pid > 1
            ):
                state: dict[str, Any] = {
                    "url": url,
                    "pid": pid,
                    "native_window": value.get("native_window") is True,
                }
                for key in ("role", "core_pid", "host_pid", "protocol", "host_kind"):
                    if key in value and value[key] is not None:
                        state[key] = value[key]
                return state
        except (OSError, TypeError, ValueError, json.JSONDecodeError):
            pass
        return None

    def existing_url(self) -> str | None:
        state = self.existing_state()
        return str(state["url"]) if state else None

    def release(self) -> None:
        self.state_path.unlink(missing_ok=True)
        if self.lock.is_locked:
            self.lock.release()


def activate_existing_instance(pid: int, *, appkit=None) -> bool:
    """Bring an existing macOS native window forward without opening a browser."""
    if (sys.platform != "darwin" and appkit is None) or pid <= 1:
        return False
    try:
        if appkit is None:
            import AppKit as appkit

        application = appkit.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        if application is None:
            return False
        options = int(appkit.NSApplicationActivateAllWindows) | int(
            appkit.NSApplicationActivateIgnoringOtherApps
        )
        return bool(application.activateWithOptions_(options))
    except Exception:
        return False


def reopen_existing_instance(
    instance: SingleInstance,
    settings: Settings,
    *,
    activator: Callable[[int], bool] | None = None,
) -> bool:
    """Handle a duplicate launch without exposing a protected server loopback URL."""
    state = instance.existing_state()
    if state is None:
        return False
    if state["native_window"]:
        activate = activator or activate_existing_instance
        if activate(int(state["pid"])):
            return True
        raise LauncherError(
            "Personal Media Tracker is already running. Bring its existing window forward "
            "from the Dock, or close it before opening the app again."
        )
    if settings.access_mode == "local":
        webbrowser.open(frontend_url(str(state["url"])))
        return True
    raise LauncherError(
        "PMT Server is already running in the background. Stop that headless server "
        "before opening the desktop application."
    )


def desktop_window_background(preferences: dict, *, system_dark: bool = False) -> str:
    """Match native desktop chrome to the saved application background."""
    theme = preferences.get("theme")
    use_dark_background = theme == "dark" or (theme == "system" and system_dark)
    background = "#151918" if use_dark_background else "#f4f2ed"
    custom = preferences.get("background_color")
    if isinstance(custom, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", custom):
        if preferences.get("background_mode") == "full":
            return custom.lower()
        try:
            strength = max(0.0, min(100.0, float(preferences.get("background_strength", 16))))
        except (TypeError, ValueError):
            strength = 16.0
        ratio = strength / 100
        custom_channels = [int(custom[index : index + 2], 16) for index in (1, 3, 5)]
        base_channels = [int(background[index : index + 2], 16) for index in (1, 3, 5)]
        blended = [
            int(custom_value * ratio + base_value * (1 - ratio) + 0.5)
            for custom_value, base_value in zip(custom_channels, base_channels, strict=True)
        ]
        return "#" + "".join(f"{channel:02x}" for channel in blended)
    return background


def macos_prefers_dark_appearance(*, appkit=None) -> bool:
    """Resolve macOS' effective appearance for the desktop startup color."""
    if sys.platform != "darwin" and appkit is None:
        return False
    try:
        if appkit is None:
            import AppKit as appkit

        appearance = appkit.NSApplication.sharedApplication().effectiveAppearance()
        match = appearance.bestMatchFromAppearancesWithNames_(
            [appkit.NSAppearanceNameAqua, appkit.NSAppearanceNameDarkAqua]
        )
        return match == appkit.NSAppearanceNameDarkAqua
    except Exception:
        return False


def desktop_window_dimension(stored: dict, name: str) -> int:
    """Return a saved desktop dimension while upgrading the former default size."""
    default = DEFAULT_DESKTOP_WINDOW_WIDTH if name == "width" else DEFAULT_DESKTOP_WINDOW_HEIGHT
    try:
        value = int(stored.get(name, default))
    except (TypeError, ValueError):
        return default
    if value == LEGACY_DESKTOP_WINDOW_SIZE[name]:
        return default
    return max(value, MINIMUM_DESKTOP_WINDOW_SIZE[name])


def saved_server_window_url(
    settings: Settings,
    local_url: str,
    *,
    client: RemoteDeviceClient | None = None,
) -> str | None:
    """Prepare an enabled saved server account for the installed app window."""
    client = client or RemoteDeviceClient(RemoteProfileStore(settings.remote_client_path))
    profiles = client.store.enabled_profiles()
    if not profiles:
        return None
    profile, handoff = client.browser_handoff(profiles[0].id)
    desktop_platform = {
        "darwin": "macos",
        "win32": "windows",
    }.get(sys.platform, "linux")
    query = urlencode({"desktop": desktop_platform, "client_return": local_url})
    fragment = urlencode({"native-session": handoff})
    return f"{profile.base_url}/?{query}#{fragment}"


def _profile_identifier(settings: Settings) -> str:
    return hashlib.sha256(str(settings.resolved_data_dir).encode("utf-8")).hexdigest()[:16]


def _native_core_settings(
    *,
    data_dir: str | None,
    host: str | None,
    port: int | None,
    packaged: bool | None = None,
) -> Settings:
    values: dict[str, Any] = {}
    env_file: Path | None = None
    if host:
        values["host"] = host
    if port is not None:
        values["port"] = port
    if data_dir:
        resolved_data = Path(data_dir).expanduser().resolve()
        env_file = resolved_data / "config" / "server.env"
        values.update(
            data_dir=resolved_data,
            database_path=resolved_data / "watchtracker.sqlite3",
            backups_dir=resolved_data / "backups",
            cache_dir=resolved_data / "cache",
            config_dir=resolved_data / "config",
            log_dir=resolved_data / "logs",
            env_path=env_file,
        )
    if packaged is not None:
        values["release_mode"] = packaged
    settings = Settings(_env_file=env_file, **values) if env_file else Settings(**values)
    settings = regular_desktop_settings(settings, command="run")
    if settings.access_mode == "local":
        settings.host = host or "127.0.0.1"
    if (
        settings.access_mode == "local"
        and port is None
        and not settings.personal_tailscale_enabled
    ):
        settings.port = 0
    settings.native_actions = True
    settings.native_bridge_transport = "native_host"
    settings.native_host_token = secrets.token_urlsafe(32)
    return settings


def _read_hello_with_timeout(
    channel: ControlChannel, *, timeout: float
) -> dict[str, Any] | None:
    result: dict[str, Any] = {}

    def reader() -> None:
        try:
            result["frame"] = channel.read_frame()
        except BaseException as exc:  # noqa: BLE001
            result["error"] = exc

    worker = threading.Thread(target=reader, name="pmt-core-handshake", daemon=True)
    worker.start()
    worker.join(timeout)
    if worker.is_alive():
        raise ProtocolError(
            "handshake_timeout",
            "Timed out waiting for the native host hello handshake.",
        )
    if "error" in result:
        error = result["error"]
        if isinstance(error, ProtocolError):
            raise error
        raise ProtocolError(
            "invalid_frame", "Failed to read native host hello frame."
        ) from error
    return result.get("frame")


def run_native_core(
    *,
    data_dir: str | None = None,
    host: str | None = None,
    port: int | None = None,
    expected_version: str | None = None,
    host_kind: str = "macos-swift",
    host_pid: int | None = None,
    packaged: bool | None = None,
    app_bundle_path: Path | None = None,
    stdin_stream: BinaryIO | None = None,
    stdout_stream: BinaryIO | None = None,
    handshake_timeout: float = DEFAULT_HANDSHAKE_TIMEOUT_SECONDS,
    controller_factory: Callable[[Any, str, int], ServerController] | None = None,
    wait_for_http: bool = True,
) -> int:
    """Run the headless supervised core process driven by a native OS host."""
    if stdin_stream is None:
        stdin_stream = sys.stdin.buffer
    if stdout_stream is None:
        control_fd = os.dup(sys.stdout.fileno())
        stdout_stream = os.fdopen(control_fd, "wb", buffering=0)
        os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    channel = ControlChannel(stdin_stream, stdout_stream)
    registry = PendingRequestRegistry()

    try:
        hello = _read_hello_with_timeout(channel, timeout=handshake_timeout)
        if hello is None:
            return 0
        if hello.get("kind") != "hello" or hello.get("runtime") != "pmt-host":
            raise ProtocolError(
                "protocol_mismatch",
                "Expected a pmt-host hello frame before starting the core.",
            )
        host_version = hello.get("version")
        if expected_version and expected_version != __version__:
            raise ProtocolError(
                "version_mismatch",
                f"Host expects core version {expected_version}, found {__version__}.",
            )
        if host_version is not None and str(host_version) != __version__:
            raise ProtocolError(
                "version_mismatch",
                f"Host version {host_version} does not match core version {__version__}.",
            )
        resolved_host_pid = hello.get("host_pid")
        if isinstance(resolved_host_pid, int) and resolved_host_pid > 1:
            host_pid = resolved_host_pid
        if isinstance(hello.get("host_kind"), str) and hello["host_kind"]:
            host_kind = hello["host_kind"]
        channel.send_hello(runtime="pmt-core", version=__version__, pid=os.getpid())
    except ProtocolError as exc:
        logger.warning("Native host handshake rejected: %s", exc.code)
        with suppress(OSError, ProtocolError):
            channel.send_error(exc)
        return 2

    settings = _native_core_settings(
        data_dir=data_dir,
        host=host,
        port=port,
        packaged=packaged,
    )
    try:
        instance = SingleInstance(settings)
    except OSError:
        channel.send_error(
            ProtocolError(
                "data_dir_unavailable",
                "Personal Media Tracker could not use its data folder. Check folder permissions.",
            )
        )
        return 2

    try:
        instance.acquire()
    except LauncherError:
        existing = instance.existing_state()
        if existing and existing.get("native_window"):
            activate_existing_instance(int(existing["pid"]))
            channel.send_error(
                ProtocolError(
                    "already_running",
                    "Personal Media Tracker is already running.",
                    details={
                        "activatable": True,
                        "target_pid": int(existing["pid"]),
                        "role": str(existing.get("role") or "standalone"),
                    },
                )
            )
            return 0
        channel.send_error(
            ProtocolError(
                "already_running",
                "Personal Media Tracker is already running in headless or browser mode.",
                details={
                    "activatable": False,
                    "role": str((existing or {}).get("role") or "standalone"),
                },
            )
        )
        return 3

    controller: ServerController | None = None
    try:
        from watchtracker.app import create_app

        channel.send_stage("initializing")
        application = create_app(
            settings,
            stage_callback=channel.send_stage,
            app_bundle_path=app_bundle_path,
        )
        factory = controller_factory or ServerController
        controller = factory(application, settings.host, settings.port)
        controller.start(wait_for_http=wait_for_http)

        if settings.personal_tailscale_enabled:
            try:
                snapshot = TailscaleAccessManager().ensure_route(
                    port=controller.port,
                    previous_managed_port=settings.personal_tailscale_target_port,
                )
                logger.info("Personal Tailscale access ready: %s", snapshot.access_url)
            except TailscaleAccessError as exc:
                logger.warning("Personal Tailscale access is unavailable: %s", exc)

        instance.publish(
            controller.url,
            native_window=True,
            host_pid=host_pid,
            core_pid=os.getpid(),
            role="native_core",
            protocol=PROTOCOL_VERSION,
            host_kind=host_kind,
        )

        remote_url: str | None = None
        if settings.access_mode == "local":
            try:
                remote_url = saved_server_window_url(settings, controller.url)
            except RemoteClientError as exc:
                logger.warning(
                    "Saved PMT Server is unavailable; opening the local library: %s", exc
                )

        ui_revision = load_frontend().revision
        channel.send(
            {
                "protocol": PROTOCOL_VERSION,
                "kind": "ready",
                "origin": controller.url,
                "ui_revision": ui_revision,
                "profile_id": _profile_identifier(settings),
                "native_bridge_token": settings.native_host_token,
                "access_mode": settings.access_mode,
                "remote_url": remote_url,
            }
        )

        shutdown_lock = getattr(application.state, "shutdown_lock", None)

        while True:
            try:
                frame = channel.read_frame()
            except ProtocolError as exc:
                logger.warning("Protocol error from native host: %s", exc.code)
                channel.send_error(exc)
                continue
            if frame is None:
                logger.info("Native host control pipe closed; shutting down core.")
                break
            logger.debug("Control frame: %s", sanitize_log_frame(frame))
            if frame.get("kind") != "request":
                continue
            request_id = frame["id"]
            method = frame["method"]
            params = frame.get("params") or {}
            try:
                call = registry.begin(request_id, method)
            except ProtocolError as exc:
                channel.send_error(exc, request_id=request_id)
                continue

            try:
                if method == "ping":
                    channel.send_result(request_id, ok=True, result={"pong": True})
                elif method == "cancel":
                    target_id = str(params.get("target_id") or "")
                    cancelled = registry.cancel(target_id) if target_id else False
                    channel.send_result(request_id, ok=True, result={"cancelled": cancelled})
                elif method == "prepare_update_install":
                    updates = getattr(application.state, "updates", None)
                    if updates is None:
                        raise ProtocolError(
                            "update_unavailable",
                            "Update service is not available in this runtime.",
                        )
                    wait_pids = [pid for pid in (host_pid, os.getpid()) if pid and pid > 1]
                    updates.launch_installer(
                        current_pid=host_pid or os.getpid(),
                        wait_pids=wait_pids,
                    )
                    channel.send_result(request_id, ok=True, result={"installing": True})
                elif method == "shutdown":
                    if call.cancelled:
                        channel.send_error(
                            ProtocolError("cancelled", "Shutdown request was cancelled."),
                            request_id=request_id,
                        )
                        continue
                    if shutdown_lock is not None:
                        with shutdown_lock:
                            pass
                    controller.stop()
                    controller = None
                    channel.send_result(request_id, ok=True, result={"stopped": True})
                    break
                else:
                    raise ProtocolError("unknown_method", f"Unknown control method: {method}.")
            except ProtocolError as exc:
                channel.send_result(request_id, ok=False, error=exc)
            except Exception as exc:  # noqa: BLE001
                channel.send_result(
                    request_id,
                    ok=False,
                    error=ProtocolError("internal_error", str(exc) or type(exc).__name__),
                )
            finally:
                registry.finish(request_id)
        return 0
    except Exception as exc:  # noqa: BLE001
        code = "migration_failed" if "database" in str(exc).lower() else "startup_failed"
        with suppress(OSError, ProtocolError):
            channel.send_error(
                ProtocolError(
                    code,
                    str(exc)
                    or "The local application server did not become ready. Open the logs folder for details.",
                )
            )
        return 1
    finally:
        if controller is not None:
            with suppress(LauncherError):
                controller.stop()
        instance.release()


def build_native_core_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="personal-media-tracker-core",
        description="Supervised headless Personal Media Tracker core helper",
    )
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--data-dir", help="explicit local data directory")
    parser.add_argument("--host", help="development host override")
    parser.add_argument("--port", type=int, help="fixed development port")
    parser.add_argument("--expected-version", help="required matching app version")
    parser.add_argument("--host-kind", default="macos-swift", help="native host identifier")
    parser.add_argument("--host-pid", type=int, help="native host process identifier")
    parser.add_argument(
        "--packaged",
        action="store_true",
        help="run with packaged release defaults",
    )
    parser.add_argument(
        "--bundle-path",
        type=Path,
        help="outer native .app bundle path when helper resides inside a bundle",
    )
    return parser


def native_core_main(argv: list[str] | None = None) -> int:
    arguments = build_native_core_parser().parse_args(argv)
    return run_native_core(
        data_dir=arguments.data_dir,
        host=arguments.host,
        port=arguments.port,
        expected_version=arguments.expected_version,
        host_kind=arguments.host_kind,
        host_pid=arguments.host_pid,
        packaged=True if arguments.packaged else None,
        app_bundle_path=arguments.bundle_path,
    )
