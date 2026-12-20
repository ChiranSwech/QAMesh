"""Pure-Python async RFC-6455 WebSocket JSON-RPC 2.0 client for mobilecli."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import ssl
import struct
import urllib.parse
from contextlib import suppress
from typing import Any

from qamesh.engines.mobilewright.models import MobileActionSpec, MobileDeviceProfile

_WS_MAGIC_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

_OP_CONTINUATION = 0x0
_OP_TEXT = 0x1
_OP_BINARY = 0x2
_OP_CLOSE = 0x8
_OP_PING = 0x9
_OP_PONG = 0xA


class MobileCLITransportError(RuntimeError):
    """Raised when establishing or maintaining a mobilecli WebSocket connection fails."""


class MobileRPCError(RuntimeError):
    """Raised when a mobilecli JSON-RPC 2.0 call returns an error response."""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        self.code = code
        self.rpc_message = message
        self.data = data
        super().__init__(f"JSON-RPC error {code}: {message}")


def build_ws_frame(opcode: int, payload: bytes, *, masked: bool = True) -> bytes:
    """Encode a single RFC-6455 WebSocket frame."""
    first_byte = 0x80 | (opcode & 0x0F)
    length = len(payload)
    mask_bit = 0x80 if masked else 0x00

    header = bytearray([first_byte])
    if length < 126:
        header.append(mask_bit | length)
    elif length < 65536:
        header.append(mask_bit | 126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(mask_bit | 127)
        header.extend(struct.pack("!Q", length))

    if masked:
        mask_key = os.urandom(4)
        header.extend(mask_key)
        masked_payload = bytes(b ^ mask_key[idx % 4] for idx, b in enumerate(payload))
        return bytes(header) + masked_payload

    return bytes(header) + payload


async def read_ws_frame(reader: asyncio.StreamReader) -> tuple[bool, int, bytes]:
    """Read a single RFC-6455 WebSocket frame from an asyncio StreamReader."""
    b1_b2 = await reader.readexactly(2)
    b1, b2 = b1_b2[0], b1_b2[1]
    fin = bool(b1 & 0x80)
    opcode = b1 & 0x0F
    is_masked = bool(b2 & 0x80)
    length = b2 & 0x7F

    if length == 126:
        length = struct.unpack("!H", await reader.readexactly(2))[0]
    elif length == 127:
        length = struct.unpack("!Q", await reader.readexactly(8))[0]

    mask_key = await reader.readexactly(4) if is_masked else b""
    payload = await reader.readexactly(length) if length > 0 else b""
    if is_masked:
        payload = bytes(b ^ mask_key[idx % 4] for idx, b in enumerate(payload))

    return fin, opcode, payload


def expected_ws_accept(sec_websocket_key: str) -> str:
    """Compute the RFC-6455 Sec-WebSocket-Accept header value."""
    digest = hashlib.sha1(f"{sec_websocket_key}{_WS_MAGIC_GUID}".encode("ascii")).digest()
    return base64.b64encode(digest).decode("ascii")


class MobileCLIRPCClient:
    """Async RFC-6455 WebSocket JSON-RPC 2.0 client communicating with mobilecli."""

    def __init__(
        self,
        ws_url: str,
        *,
        headers: dict[str, str] | None = None,
        timeout_seconds: float = 15.0,
    ) -> None:
        self.ws_url = ws_url
        self.headers = dict(headers or {})
        self.timeout_seconds = timeout_seconds

        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._write_lock = asyncio.Lock()
        self._next_id = 0
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._closed = False

    async def __aenter__(self) -> MobileCLIRPCClient:
        await self.connect()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    async def connect(self) -> None:
        """Open TCP/TLS socket and perform the WebSocket HTTP Upgrade handshake."""
        parsed = urllib.parse.urlparse(self.ws_url)
        if parsed.scheme not in {"ws", "wss"} or not parsed.hostname:
            raise MobileCLITransportError(f"Invalid mobilecli WebSocket URL: '{self.ws_url}'")

        for h_name, h_val in self.headers.items():
            if "\r" in h_name or "\n" in h_name or "\r" in h_val or "\n" in h_val:
                raise MobileCLITransportError(
                    "Invalid CR/LF characters detected in mobilecli WebSocket header"
                )

        host = parsed.hostname
        port = parsed.port or (443 if parsed.scheme == "wss" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        ssl_ctx = ssl.create_default_context() if parsed.scheme == "wss" else None
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(host, port, ssl=ssl_ctx),
                timeout=self.timeout_seconds,
            )
        except Exception as exc:
            raise MobileCLITransportError(
                f"Failed to connect to mobilecli at '{self.ws_url}': {exc}"
            ) from exc

        key = base64.b64encode(os.urandom(16)).decode("ascii")
        host_header = f"{host}:{port}" if parsed.port else host
        req_lines = [
            f"GET {path} HTTP/1.1",
            f"Host: {host_header}",
            "Upgrade: websocket",
            "Connection: Upgrade",
            f"Sec-WebSocket-Key: {key}",
            "Sec-WebSocket-Version: 13",
        ]
        for h_name, h_val in self.headers.items():
            req_lines.append(f"{h_name}: {h_val}")
        req_lines.extend(["", ""])

        writer.write("\r\n".join(req_lines).encode("latin-1"))
        await asyncio.wait_for(writer.drain(), timeout=self.timeout_seconds)

        try:
            raw_headers = await asyncio.wait_for(
                reader.readuntil(b"\r\n\r\n"),
                timeout=self.timeout_seconds,
            )
        except Exception as exc:
            writer.close()
            raise MobileCLITransportError(
                f"WebSocket handshake failed for '{self.ws_url}': {exc}"
            ) from exc

        header_text = raw_headers.decode("latin-1", errors="replace")
        lines = header_text.split("\r\n")
        status_line = lines[0] if lines else ""
        status_parts = status_line.strip().split()
        if (
            len(status_parts) < 2
            or not status_parts[0].upper().startswith("HTTP/")
            or status_parts[1] != "101"
        ):
            writer.close()
            raise MobileCLITransportError(
                f"WebSocket server rejected upgrade ({status_line.strip()}) at '{self.ws_url}'"
            )

        resp_headers: dict[str, str] = {}
        for line in lines[1:]:
            if ":" in line:
                k, _, v = line.partition(":")
                resp_headers[k.strip().lower()] = v.strip()

        if resp_headers.get("upgrade", "").lower() != "websocket":
            writer.close()
            raise MobileCLITransportError(
                f"WebSocket server at '{self.ws_url}' omitted 'Upgrade: websocket' header"
            )
        conn_tokens = {tok.strip().lower() for tok in resp_headers.get("connection", "").split(",")}
        if "upgrade" not in conn_tokens:
            writer.close()
            raise MobileCLITransportError(
                f"WebSocket server at '{self.ws_url}' omitted 'Connection: Upgrade' header"
            )

        accept = resp_headers.get("sec-websocket-accept")
        if accept != expected_ws_accept(key):
            writer.close()
            raise MobileCLITransportError("Invalid Sec-WebSocket-Accept returned by mobilecli")

        self._reader = reader
        self._writer = writer
        self._closed = False
        self._reader_task = asyncio.create_task(self._read_loop())

    async def _send_frame(self, opcode: int, payload: bytes) -> None:
        if self._writer is None or self._closed:
            raise MobileCLITransportError("WebSocket connection is closed")
        frame = build_ws_frame(opcode, payload, masked=True)
        async with self._write_lock:
            self._writer.write(frame)
            await asyncio.wait_for(self._writer.drain(), timeout=self.timeout_seconds)

    async def _read_loop(self) -> None:
        assert self._reader is not None
        fragments: list[bytes] = []
        fragment_opcode: int | None = None

        try:
            while not self._closed:
                fin, opcode, payload = await read_ws_frame(self._reader)

                if opcode == _OP_PING:
                    await self._send_frame(_OP_PONG, payload)
                    continue
                if opcode == _OP_PONG:
                    continue
                if opcode == _OP_CLOSE:
                    break

                if opcode in {_OP_TEXT, _OP_BINARY}:
                    if not fin:
                        fragment_opcode = opcode
                        fragments = [payload]
                        continue
                    message_bytes = payload
                elif opcode == _OP_CONTINUATION and fragment_opcode is not None:
                    fragments.append(payload)
                    if not fin:
                        continue
                    message_bytes = b"".join(fragments)
                    fragments = []
                    fragment_opcode = None
                else:
                    continue

                self._dispatch_message(message_bytes)
        except asyncio.IncompleteReadError:
            pass
        except Exception as exc:
            self._fail_all_pending(MobileCLITransportError(f"WebSocket read failure: {exc}"))
        finally:
            self._fail_all_pending(MobileCLITransportError("WebSocket connection closed"))

    def _fail_all_pending(self, exc: Exception) -> None:
        for future in self._pending.values():
            if not future.done():
                future.set_exception(exc)
        self._pending.clear()

    def _dispatch_message(self, payload: bytes) -> None:
        try:
            parsed = json.loads(payload.decode("utf-8"))
        except Exception:
            return
        if not isinstance(parsed, dict) or "id" not in parsed:
            return

        req_id = parsed["id"]
        if not isinstance(req_id, int):
            return
        future = self._pending.pop(req_id, None)
        if future is None or future.done():
            return

        if "error" in parsed and parsed["error"] is not None:
            err = parsed["error"]
            if isinstance(err, dict):
                future.set_exception(
                    MobileRPCError(
                        code=int(err.get("code", -32000)),
                        message=str(err.get("message") or "RPC call failed"),
                        data=err.get("data"),
                    )
                )
            else:
                future.set_exception(MobileRPCError(-32000, str(err)))
            return

        future.set_result(parsed.get("result"))

    async def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout_seconds: float | None = None,
    ) -> Any:
        """Send a JSON-RPC 2.0 request and await the correlated response."""
        if self._writer is None or self._closed:
            raise MobileCLITransportError("WebSocket client is not connected")

        self._next_id += 1
        req_id = self._next_id
        loop = asyncio.get_running_loop()
        future: asyncio.Future[Any] = loop.create_future()
        self._pending[req_id] = future

        body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "method": method,
                "params": params or {},
            }
        ).encode("utf-8")

        try:
            await self._send_frame(_OP_TEXT, body)
            return await asyncio.wait_for(
                future,
                timeout=timeout_seconds or self.timeout_seconds,
            )
        except TimeoutError as exc:
            raise MobileCLITransportError(
                f"mobilecli JSON-RPC call '{method}' timed out after "
                f"{timeout_seconds or self.timeout_seconds:.1f}s"
            ) from exc
        finally:
            self._pending.pop(req_id, None)

    async def list_devices(self) -> list[dict[str, Any]]:
        """Query attached devices/simulators from mobilecli."""
        res = await self.call("device.list")
        if isinstance(res, dict) and isinstance(res.get("devices"), list):
            return [d for d in res["devices"] if isinstance(d, dict)]
        if isinstance(res, list):
            return [d for d in res if isinstance(d, dict)]
        return []

    async def start_session(
        self,
        profile: MobileDeviceProfile,
        *,
        app_id: str | None = None,
        traceparent: str | None = None,
        tracestate: str | None = None,
    ) -> dict[str, Any]:
        """Start or attach to a mobile device session."""
        params: dict[str, Any] = {
            "platform": profile.platform,
            "device_id": profile.device_id,
            "profile": profile.model_dump(mode="json", exclude_none=True),
        }
        effective_app = app_id or profile.app_id
        if effective_app:
            params["app_id"] = effective_app
        if traceparent:
            params["traceparent"] = traceparent
        if tracestate:
            params["tracestate"] = tracestate
        res = await self.call("session.start", params)
        return res if isinstance(res, dict) else {"session_id": str(res or "default")}

    async def end_session(self, session_id: str) -> None:
        """Close an active mobilecli session gracefully."""
        with suppress(Exception):
            await self.call("session.end", {"session_id": session_id}, timeout_seconds=5.0)

    async def execute_action(
        self,
        session_id: str,
        action: MobileActionSpec,
        *,
        traceparent: str | None = None,
        tracestate: str | None = None,
    ) -> dict[str, Any]:
        """Execute a declarative mobile action over mobilecli JSON-RPC."""
        params: dict[str, Any] = {
            "session_id": session_id,
            "action": action.action,
            **action.model_dump(mode="json", exclude={"action"}, exclude_none=True),
        }
        if traceparent:
            params["traceparent"] = traceparent
        if tracestate:
            params["tracestate"] = tracestate
        res = await self.call("action.execute", params)
        return res if isinstance(res, dict) else {"result": res}

    async def capture_screenshot(
        self,
        session_id: str,
        *,
        timeout_seconds: float | None = None,
    ) -> bytes | None:
        """Capture a PNG screenshot from the mobile device session."""
        res = await self.call(
            "device.screenshot",
            {"session_id": session_id},
            timeout_seconds=timeout_seconds,
        )
        if isinstance(res, dict):
            raw_b64 = res.get("png_base64") or res.get("data_base64") or res.get("data")
            if isinstance(raw_b64, str) and raw_b64:
                return base64.b64decode(raw_b64)
        elif isinstance(res, str) and res:
            return base64.b64decode(res)
        return None

    async def get_ui_tree(
        self,
        session_id: str,
        *,
        timeout_seconds: float | None = None,
    ) -> Any:
        """Retrieve the current mobile accessibility/view hierarchy tree."""
        return await self.call(
            "device.ui_tree",
            {"session_id": session_id},
            timeout_seconds=timeout_seconds,
        )

    async def close(self) -> None:
        """Send WebSocket Close frame and tear down socket resources."""
        if self._closed:
            return
        self._closed = True
        if self._writer is not None:
            with suppress(Exception):
                frame = build_ws_frame(_OP_CLOSE, b"", masked=True)
                async with self._write_lock:
                    self._writer.write(frame)
                    await asyncio.wait_for(self._writer.drain(), timeout=1.0)
        if self._reader_task is not None:
            self._reader_task.cancel()
            with suppress(BaseException):
                await self._reader_task
        if self._writer is not None:
            with suppress(Exception):
                self._writer.close()
                await self._writer.wait_closed()
        self._fail_all_pending(MobileCLITransportError("WebSocket connection closed"))
