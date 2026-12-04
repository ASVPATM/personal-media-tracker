"""Versioned framed-JSON control protocol for supervised native desktop hosts."""

from __future__ import annotations

import json
import threading
from collections import deque
from dataclasses import dataclass
from typing import Any, BinaryIO

PROTOCOL_VERSION = 1
MAX_FRAME_BYTES = 64 * 1024
MAX_PENDING_CALLS = 64
MAX_RECENT_IDS = 512

VALID_KINDS = frozenset({"hello", "stage", "ready", "request", "result", "error"})
SENSITIVE_FRAME_FIELDS = frozenset(
    {
        "native_bridge_token",
        "native_host_token",
        "remote_url",
        "token",
        "cookie",
        "cookies",
        "authorization",
        "password",
        "secret",
    }
)


class ProtocolError(RuntimeError):
    """Typed control-protocol failure safe to serialize across process boundaries."""

    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}

    def to_frame(self, *, request_id: str | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "protocol": PROTOCOL_VERSION,
            "kind": "error",
            "code": self.code,
            "message": self.message,
        }
        if self.details:
            payload["details"] = self.details
        if request_id is not None:
            payload["id"] = request_id
        return payload


def encode_frame(payload: dict[str, Any], *, max_bytes: int = MAX_FRAME_BYTES) -> bytes:
    """Serialize one protocol v1 control frame as newline-delimited UTF-8 JSON."""
    if not isinstance(payload, dict):
        raise ProtocolError("invalid_frame", "Control frame must be a JSON object.")
    if payload.get("protocol") != PROTOCOL_VERSION:
        raise ProtocolError("protocol_mismatch", "Unsupported control protocol version.")
    kind = payload.get("kind")
    if not isinstance(kind, str) or kind not in VALID_KINDS:
        raise ProtocolError("invalid_frame", "Control frame has an unknown kind.")
    encoded = (json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + "\n").encode(
        "utf-8"
    )
    if len(encoded) > max_bytes:
        raise ProtocolError(
            "frame_too_large", "Control frame exceeded the maximum allowed size."
        )
    return encoded


def decode_frame(raw: bytes | str, *, max_bytes: int = MAX_FRAME_BYTES) -> dict[str, Any]:
    """Parse and validate one incoming protocol v1 control frame."""
    raw_bytes = raw.encode("utf-8") if isinstance(raw, str) else bytes(raw)
    if len(raw_bytes) > max_bytes:
        raise ProtocolError(
            "frame_too_large", "Control frame exceeded the maximum allowed size."
        )
    line = raw_bytes.strip()
    if not line:
        raise ProtocolError("invalid_frame", "Control frame is empty.")
    try:
        payload = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ProtocolError("invalid_frame", "Control frame is not valid JSON.") from exc
    if not isinstance(payload, dict):
        raise ProtocolError("invalid_frame", "Control frame must be a JSON object.")
    protocol = payload.get("protocol")
    if protocol != PROTOCOL_VERSION:
        raise ProtocolError(
            "protocol_mismatch",
            f"Unsupported control protocol version: {protocol!r}.",
        )
    kind = payload.get("kind")
    if not isinstance(kind, str) or kind not in VALID_KINDS:
        raise ProtocolError("invalid_frame", "Control frame has an unknown kind.")
    if kind == "request":
        request_id = payload.get("id")
        method = payload.get("method")
        params = payload.get("params", {})
        if not isinstance(request_id, str) or not request_id or len(request_id) > 128:
            raise ProtocolError("invalid_request", "Request id must be a non-empty string.")
        if not isinstance(method, str) or not method or len(method) > 80:
            raise ProtocolError("invalid_request", "Request method must be a non-empty string.")
        if not isinstance(params, dict):
            raise ProtocolError("invalid_request", "Request params must be a JSON object.")
    return payload


def sanitize_log_frame(frame: dict[str, Any]) -> dict[str, Any]:
    """Extract only correlation and timing fields for diagnostics; omit tokens and paths."""
    summary: dict[str, Any] = {
        "protocol": frame.get("protocol"),
        "kind": frame.get("kind"),
    }
    for key in ("id", "method", "name", "ok", "code", "runtime", "version"):
        if key in frame and key not in SENSITIVE_FRAME_FIELDS:
            summary[key] = frame[key]
    return summary


@dataclass
class PendingCall:
    request_id: str
    method: str
    cancelled: bool = False


class PendingRequestRegistry:
    """Track active and recently seen request IDs with bounded concurrency."""

    def __init__(
        self,
        *,
        max_pending: int = MAX_PENDING_CALLS,
        recent_capacity: int = MAX_RECENT_IDS,
    ):
        self._max_pending = max_pending
        self._recent_capacity = recent_capacity
        self._lock = threading.Lock()
        self._pending: dict[str, PendingCall] = {}
        self._seen_order: deque[str] = deque()
        self._seen_ids: set[str] = set()

    def begin(self, request_id: str, method: str) -> PendingCall:
        with self._lock:
            if request_id in self._pending or request_id in self._seen_ids:
                raise ProtocolError(
                    "duplicate_request_id",
                    f"Request id {request_id!r} has already been used.",
                )
            if len(self._pending) >= self._max_pending:
                raise ProtocolError(
                    "too_many_pending",
                    "Too many concurrent control requests are already active.",
                )
            call = PendingCall(request_id=request_id, method=method)
            self._pending[request_id] = call
            self._seen_ids.add(request_id)
            self._seen_order.append(request_id)
            while len(self._seen_order) > self._recent_capacity:
                evicted = self._seen_order.popleft()
                if evicted not in self._pending:
                    self._seen_ids.discard(evicted)
            return call

    def cancel(self, request_id: str) -> bool:
        with self._lock:
            call = self._pending.get(request_id)
            if call is None:
                return False
            call.cancelled = True
            return True

    def finish(self, request_id: str) -> PendingCall | None:
        with self._lock:
            return self._pending.pop(request_id, None)

    def active_count(self) -> int:
        with self._lock:
            return len(self._pending)


class ControlChannel:
    """Thread-safe newline-framed JSON pipe between the host and core helper."""

    def __init__(
        self,
        reader: BinaryIO,
        writer: BinaryIO,
        *,
        max_frame_bytes: int = MAX_FRAME_BYTES,
    ):
        self._reader = reader
        self._writer = writer
        self._max_frame_bytes = max_frame_bytes
        self._write_lock = threading.Lock()

    def send(self, payload: dict[str, Any]) -> None:
        encoded = encode_frame(payload, max_bytes=self._max_frame_bytes)
        with self._write_lock:
            self._writer.write(encoded)
            self._writer.flush()

    def send_hello(self, *, runtime: str, version: str, pid: int | None = None) -> None:
        payload: dict[str, Any] = {
            "protocol": PROTOCOL_VERSION,
            "kind": "hello",
            "runtime": runtime,
            "version": version,
        }
        if pid is not None:
            payload["pid"] = pid
        self.send(payload)

    def send_stage(self, name: str) -> None:
        self.send({"protocol": PROTOCOL_VERSION, "kind": "stage", "name": name})

    def send_result(
        self,
        request_id: str,
        *,
        ok: bool = True,
        result: dict[str, Any] | None = None,
        error: ProtocolError | None = None,
    ) -> None:
        payload: dict[str, Any] = {
            "protocol": PROTOCOL_VERSION,
            "kind": "result",
            "id": request_id,
            "ok": ok,
        }
        if result is not None:
            payload["result"] = result
        if error is not None:
            payload["error"] = {"code": error.code, "message": error.message}
        self.send(payload)

    def send_error(self, error: ProtocolError, *, request_id: str | None = None) -> None:
        self.send(error.to_frame(request_id=request_id))

    def read_frame(self) -> dict[str, Any] | None:
        """Read one bounded newline-delimited frame; returns None on clean EOF."""
        chunk = self._reader.readline(self._max_frame_bytes + 1)
        if not chunk:
            return None
        if len(chunk) > self._max_frame_bytes and not chunk.endswith(b"\n"):
            # Drain remainder of the oversized line up to newline or EOF so the stream stays aligned.
            while True:
                tail = self._reader.readline(self._max_frame_bytes)
                if not tail or tail.endswith(b"\n"):
                    break
            raise ProtocolError(
                "frame_too_large", "Control frame exceeded the maximum allowed size."
            )
        if len(chunk) > self._max_frame_bytes:
            raise ProtocolError(
                "frame_too_large", "Control frame exceeded the maximum allowed size."
            )
        return decode_frame(chunk, max_bytes=self._max_frame_bytes)
