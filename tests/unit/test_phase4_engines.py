"""Unit tests for Phase 4 Mobilewright and Accessibility models, WS framing, and discovery."""

from __future__ import annotations

import asyncio
import urllib.parse
from pathlib import Path
from unittest.mock import patch

import pytest

from qamesh.core.config import QAMeshConfig
from qamesh.core.discovery import discover_routes
from qamesh.core.events import LayerType
from qamesh.engines.accessibility import (
    A11yDeviceProfile,
    A11yRuleThresholds,
    compute_box_intersection_area,
    filter_blocking_findings,
)
from qamesh.engines.mobilewright import (
    MobileActionSpec,
    MobileDeviceProfile,
    MobilewrightEngineAdapter,
)
from qamesh.engines.mobilewright.ws_rpc import build_ws_frame, expected_ws_accept, read_ws_frame


def test_mobile_action_validation_and_device_info() -> None:
    profile = MobileDeviceProfile(
        name="pixel_8",
        platform="android",
        device_id="emulator-5554",
        os_version="15",
        model="Pixel 8",
        viewport_width=412,
        viewport_height=915,
    )
    info = profile.to_device_info()
    assert info["profile_name"] == "pixel_8"
    assert info["platform"] == "android"
    assert info["device_id"] == "emulator-5554"

    with pytest.raises(ValueError, match="requires 'url'"):
        MobileActionSpec(action="open_url")
    with pytest.raises(ValueError, match="requires 'selector'"):
        MobileActionSpec(action="assert_visible")
    with pytest.raises(ValueError, match="requires either 'selector' or"):
        MobileActionSpec(action="tap")
    with pytest.raises(ValueError, match="requires 'direction'"):
        MobileActionSpec(action="swipe")

    valid_tap = MobileActionSpec(action="tap", selector="login_btn", selector_type="id")
    assert valid_tap.selector == "login_btn"


def test_websocket_frame_roundtrip_and_accept_digest() -> None:
    # RFC-6455 section 1.3 known test vector
    assert expected_ws_accept("dGhlIHNhbXBsZSBub25jZQ==") == "s3pPLMBiTxaQ9kYGzzhZRbK+xOo="

    async def _roundtrip() -> tuple[bool, int, bytes]:
        payload = b'{"jsonrpc":"2.0","id":1,"method":"device.list"}'
        framed = build_ws_frame(0x1, payload, masked=True)
        reader = asyncio.StreamReader()
        reader.feed_data(framed)
        reader.feed_eof()
        return await read_ws_frame(reader)

    fin, opcode, decoded = asyncio.run(_roundtrip())
    assert fin is True
    assert opcode == 0x1
    assert b'"device.list"' in decoded


def test_accessibility_geometry_math_and_threshold_filtering() -> None:
    assert compute_box_intersection_area((0, 0, 100, 40), (60, 10, 80, 40)) == pytest.approx(1200.0)
    assert compute_box_intersection_area((0, 0, 40, 40), (50, 0, 40, 40)) == 0.0

    profile = A11yDeviceProfile(name="iphone_mobile", is_mobile=True, has_touch=True, rtl=True)
    dinfo = profile.to_device_info()
    assert dinfo["platform"] == "mobile_web"
    assert dinfo["rtl"] is True

    report = {
        "violations": [
            {"id": "image-alt", "impact": "critical"},
            {"id": "region", "impact": "moderate"},
        ],
        "geometry": {"issues": [{"check": "overlap", "element": "button#a"}]},
    }
    block_axe, block_geom = filter_blocking_findings(
        report,
        A11yRuleThresholds(fail_on_impacts=["critical", "serious"], fail_on_geometry_issues=True),
    )
    assert [v["id"] for v in block_axe] == ["image-alt"]
    assert len(block_geom) == 1

    relaxed_axe, relaxed_geom = filter_blocking_findings(
        report,
        A11yRuleThresholds(fail_on_impacts=["critical"], fail_on_geometry_issues=False),
    )
    assert len(relaxed_axe) == 1
    assert relaxed_geom == []


def test_static_discovery_covers_mobile_and_accessibility_layers(tmp_path: Path) -> None:
    cfg = QAMeshConfig.model_validate(
        {
            "version": "1",
            "engines": {
                "mobile": {
                    "enabled": True,
                    "options": {
                        "scenarios": [
                            {
                                "name": "deep_link_flow",
                                "actions": [{"action": "open_url", "url": "myapp://checkout"}],
                            }
                        ]
                    },
                },
                "accessibility": {
                    "enabled": True,
                    "options": {
                        "targets": [{"name": "checkout_a11y", "url": "/checkout"}],
                    },
                },
            },
        }
    )
    a11y_routes = discover_routes(config=cfg, root_dir=tmp_path, layer=LayerType.ACCESSIBILITY)
    assert a11y_routes.total_routes == 1
    assert a11y_routes.routes[0].route == "/checkout"

    mobile_routes = discover_routes(config=cfg, root_dir=tmp_path, layer=LayerType.MOBILE)
    assert mobile_routes.total_routes == 1
    assert mobile_routes.routes[0].route == "myapp://checkout"
    assert mobile_routes.routes[0].method == "DEEP_LINK"


def test_ws_probe_handles_aborted_and_partial_sockets() -> None:
    parsed = urllib.parse.urlparse("ws://127.0.0.1:9000/rpc?token=probe_tok")

    class _FakeProbeSock:
        def __init__(self, responses: list[bytes] | None = None, exc: BaseException | None = None):
            self._chunks = list(responses or [])
            self._exc = exc
            self.sent: bytes = b""

        def settimeout(self, _timeout: float) -> None:
            return None

        def sendall(self, data: bytes) -> None:
            self.sent += data

        def recv(self, _size: int) -> bytes:
            if self._chunks:
                return self._chunks.pop(0)
            if self._exc is not None:
                raise self._exc
            return b""

        def close(self) -> None:
            return None

    # Empty close, ConnectionResetError, ConnectionAbortedError must NEVER report ready
    for failure_sock, expected_hint in (
        (_FakeProbeSock(responses=[]), "empty connection close"),
        (_FakeProbeSock(exc=ConnectionResetError("reset")), "connection reset"),
        (_FakeProbeSock(exc=ConnectionAbortedError("WinError 10053")), "connection aborted"),
        (_FakeProbeSock(responses=[b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok"]), "200 OK"),
        (
            _FakeProbeSock(
                responses=[
                    b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                    b"Connection: Upgrade\r\nSec-WebSocket-Accept: wrong==\r\n\r\n"
                ]
            ),
            "Sec-WebSocket-Accept",
        ),
    ):
        with patch("socket.create_connection", return_value=failure_sock):
            ready, reason = MobilewrightEngineAdapter._probe_ws_handshake_detail(
                parsed,
                "127.0.0.1",
                9000,
                headers={"X-Mobile-Auth": "probe-hdr"},
            )
            assert ready is False
            assert expected_hint in reason

    # Genuine RFC-6455 HTTP 101 Upgrade with matching Sec-WebSocket-Accept returns True
    class _ValidWSSock:
        def __init__(self) -> None:
            self._sent = bytearray()
            self._resp = b""

        def settimeout(self, _timeout: float) -> None:
            return None

        def sendall(self, data: bytes) -> None:
            self._sent.extend(data)
            key = ""
            for line in self._sent.decode("latin-1").split("\r\n"):
                if line.lower().startswith("sec-websocket-key:"):
                    key = line.split(":", 1)[1].strip()
                    break
            assert key
            accept = expected_ws_accept(key)
            self._resp = (
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
            ).encode("latin-1")

        def recv(self, size: int) -> bytes:
            out, self._resp = self._resp[:size], self._resp[size:]
            return out

        def close(self) -> None:
            return None

    valid_sock = _ValidWSSock()
    with patch("socket.create_connection", return_value=valid_sock):
        ready, reason = MobilewrightEngineAdapter._probe_ws_handshake_detail(
            parsed,
            "127.0.0.1",
            9000,
            headers={"X-Mobile-Auth": "probe-hdr"},
        )
        assert ready is True
        assert reason == "ok"
        sent_text = valid_sock._sent.decode("latin-1")
        assert "GET /rpc?token=probe_tok HTTP/1.1" in sent_text
        assert "X-Mobile-Auth: probe-hdr" in sent_text
