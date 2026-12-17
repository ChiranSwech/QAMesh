"""Shared pytest fixtures for QAMesh unit, integration, and contract suites."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from qamesh.core.config import ExecutionConfig, QAMeshConfig, StorageConfig
from qamesh.core.plugins import PluginRegistry
from qamesh.core.storage import SQLiteStore
from qamesh.engines.accessibility import AccessibilityEnginePlugin
from qamesh.engines.api import ApiEnginePlugin
from qamesh.engines.dummy import DummyEnginePlugin
from qamesh.engines.evals import EvalsEnginePlugin
from qamesh.engines.explore import ExplorationEnginePlugin
from qamesh.engines.k6 import K6EnginePlugin
from qamesh.engines.mobilewright import MobilewrightEnginePlugin
from qamesh.engines.playwright import PlaywrightEnginePlugin


@pytest.fixture()
def tmp_config(tmp_path: Path) -> QAMeshConfig:
    """Provide an isolated QAMeshConfig writing DB and artifacts under tmp_path."""
    return QAMeshConfig(
        project_name="test-suite-project",
        environment="ci",
        storage=StorageConfig(sqlite_path=tmp_path / "qamesh.db"),
        execution=ExecutionConfig(artifacts_dir=tmp_path / "artifacts"),
    )


@pytest.fixture()
def sqlite_store(tmp_path: Path) -> Iterator[SQLiteStore]:
    """Provide an initialized file-backed SQLiteStore cleaned up after each test."""
    store = SQLiteStore(tmp_path / "store.db")
    store.initialize()
    try:
        yield store
    finally:
        store.close()


@pytest.fixture()
def dummy_registry() -> PluginRegistry:
    """Provide an isolated PluginRegistry containing DummyEnginePlugin."""
    registry = PluginRegistry()
    registry.register_plugin(DummyEnginePlugin(), name="dummy")
    return registry


@pytest.fixture()
def phase1_registry() -> PluginRegistry:
    """Provide an isolated PluginRegistry containing Dummy, API, and Playwright plugins."""
    registry = PluginRegistry()
    registry.register_plugin(DummyEnginePlugin(), name="dummy")
    registry.register_plugin(ApiEnginePlugin(), name="api")
    registry.register_plugin(PlaywrightEnginePlugin(), name="playwright")
    return registry


@pytest.fixture()
def phase4_registry() -> PluginRegistry:
    """Provide an isolated PluginRegistry with Phase 0-4 built-in engine plugins."""
    registry = PluginRegistry()
    registry.register_plugin(DummyEnginePlugin(), name="dummy")
    registry.register_plugin(ApiEnginePlugin(), name="api")
    registry.register_plugin(PlaywrightEnginePlugin(), name="playwright")
    registry.register_plugin(MobilewrightEnginePlugin(), name="mobile")
    registry.register_plugin(AccessibilityEnginePlugin(), name="accessibility")
    return registry


@pytest.fixture()
def phase6_registry() -> PluginRegistry:
    """Provide an isolated PluginRegistry with Phase 0-6 built-in engine plugins."""
    registry = PluginRegistry()
    registry.register_plugin(DummyEnginePlugin(), name="dummy")
    registry.register_plugin(ApiEnginePlugin(), name="api")
    registry.register_plugin(PlaywrightEnginePlugin(), name="playwright")
    registry.register_plugin(MobilewrightEnginePlugin(), name="mobile")
    registry.register_plugin(AccessibilityEnginePlugin(), name="accessibility")
    registry.register_plugin(K6EnginePlugin(), name="k6")
    registry.register_plugin(EvalsEnginePlugin(), name="evals")
    registry.register_plugin(ExplorationEnginePlugin(), name="explore")
    return registry


@dataclass
class RecordedHttpRequest:
    method: str
    path: str
    headers: dict[str, str]
    body: str


@dataclass
class LocalTestServer:
    base_url: str
    requests: list[RecordedHttpRequest] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def record(self, method: str, path: str, headers: dict[str, str], body: str) -> None:
        with self._lock:
            self.requests.append(
                RecordedHttpRequest(method=method, path=path, headers=headers, body=body)
            )

    def requests_for(self, path: str) -> list[RecordedHttpRequest]:
        with self._lock:
            return [req for req in self.requests if req.path == path]


@pytest.fixture()
def local_test_server() -> Iterator[LocalTestServer]:
    """Spin up a local HTTP server echoing W3C traceparent headers for web & API tests."""
    tracker = LocalTestServer(base_url="")

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return None

        def _handle(self, method: str) -> None:
            length = int(self.headers.get("Content-Length", "0") or "0")
            body = self.rfile.read(length).decode("utf-8") if length > 0 else ""
            hdrs = {k.lower(): v for k, v in self.headers.items()}
            tracker.record(method, self.path, hdrs, body)
            incoming_tp = hdrs.get("traceparent", "")

            if self.path == "/":
                html = b"""<!doctype html>
<html>
<head><title>QAMesh Test App</title></head>
<body>
  <h1>QAMesh Demo</h1>
  <div id="items">loading</div>
  <button id="refresh-btn" type="button">Refresh</button>
  <script>
    async function loadItems() {
      const resp = await fetch('/api/items');
      const data = await resp.json();
      document.getElementById('items').textContent =
        data.items[0].name + ':' + (data.traceparent || 'none');
    }
    document.getElementById('refresh-btn').addEventListener('click', loadItems);
    loadItems();
  </script>
</body>
</html>"""
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                if incoming_tp:
                    self.send_header("traceparent", incoming_tp)
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
                return

            if self.path == "/a11y-clean":
                html = b"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>Clean Accessible Page</title>
  <style>
    body { margin: 0; padding: 16px; background: #ffffff; color: #111827; font-family: sans-serif; }
    input { min-height: 36px; padding: 6px 10px; box-sizing: border-box; font-size: 16px; }
    .btn { min-width: 48px; min-height: 44px; padding: 10px 16px; margin-right: 12px;
           background: #1d4ed8; color: #ffffff; border: none; font-size: 16px; }
  </style>
</head>
<body>
  <main>
    <h1>Accessible Overview</h1>
    <p>All controls have clear labels and contrast.</p>
    <label for="email-input">Email</label>
    <input id="email-input" type="email" value="qa@example.com" />
    <div style="margin-top: 12px;">
      <button id="save-btn" class="btn" type="button">Save Changes</button>
      <a href="/a11y-clean" style="display:inline-block;padding:12px;">Reload Page</a>
    </div>
  </main>
</body>
</html>"""
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                if incoming_tp:
                    self.send_header("traceparent", incoming_tp)
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
                return

            if self.path == "/a11y-issues":
                html = b"""<!doctype html>
<html>
<head><meta charset="utf-8" /></head>
<body style="background:#ffffff;margin:0;">
  <p style="color:#d1d5db;background:#ffffff;font-size:14px;">Low contrast copy</p>
  <img src="data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw==" />
  <input id="unlabeled-field" type="text" />
  <button id="empty-btn" type="button" style="width:14px;height:14px;"></button>
  <div style="display:flex;">
    <button id="ov-a" type="button" style="width:90px;height:36px;">First</button>
    <button id="ov-b" type="button"
      style="width:90px;height:36px;margin-left:-40px;">Second</button>
  </div>
  <div id="wide-box" style="width:1800px;height:20px;">Overflow</div>
</body>
</html>"""
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                if incoming_tp:
                    self.send_header("traceparent", incoming_tp)
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
                return

            if self.path == "/a11y-rtl":
                html = b"""<!doctype html>
<html lang="ar" dir="rtl">
<head><meta charset="utf-8" /><title>RTL Page</title></head>
<body style="background:#ffffff;color:#111827;margin:16px;">
  <h1>RTL Dashboard</h1>
  <button type="button" style="min-width:48px;min-height:44px;">Submit RTL</button>
</body>
</html>"""
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
                return

            if self.path == "/a11y-auth":
                html = b"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8" /><title>Auth Login</title></head>
<body style="background:#ffffff;color:#111827;margin:16px;">
  <label for="user-field">Username</label>
  <input id="user-field" type="text"
    style="min-height:36px;padding:6px 10px;box-sizing:border-box;" />
  <button id="login-submit" type="button" style="min-width:48px;min-height:44px;"
    onclick="document.getElementById('auth-status').textContent='signed-in';window.sessionAuth='ok';">
    Sign In
  </button>
  <div id="auth-status">anonymous</div>
</body>
</html>"""
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
                return

            if self.path == "/explore-home":
                html = b"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8" /><title>Explore Storefront</title></head>
<body style="background:#fff;color:#111827;margin:16px;font-family:sans-serif;">
  <h1>Explore Storefront</h1>
  <label for="coupon-input">Coupon</label>
  <input id="coupon-input" type="text" style="min-height:44px;padding:6px 10px;" />
  <button id="legacy-checkout" type="button"
    style="min-width:120px;min-height:44px;"
    onclick="document.getElementById('explore-result').textContent='checkout-started';">
    Continue Checkout
  </button>
  <a id="details-link" href="/explore-details" style="display:inline-block;padding:12px;">
    View Details
  </a>
  <div id="explore-result">idle</div>
</body>
</html>"""
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
                return

            if self.path == "/explore-details":
                html = b"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8" /><title>Explore Details</title></head>
<body style="background:#fff;color:#111827;margin:16px;font-family:sans-serif;">
  <h1>Product Details</h1>
  <p>Clean detail view.</p>
</body>
</html>"""
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
                return

            if self.path == "/explore-drifted":
                html = b"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8" /><title>Drifted Storefront</title></head>
<body style="background:#fff;color:#111827;margin:16px;font-family:sans-serif;">
  <h1>Explore Storefront v2</h1>
  <label for="coupon-input">Coupon</label>
  <input id="coupon-input" type="text" style="min-height:44px;padding:6px 10px;" />
  <button id="renamed-checkout-v2" data-testid="submit-action" type="button"
    style="min-width:120px;min-height:44px;"
    onclick="document.getElementById('explore-result').textContent='checkout-started';">
    Continue Checkout
  </button>
  <div id="explore-result">idle</div>
</body>
</html>"""
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
                return

            if self.path == "/visual-qa-broken":
                html = b"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8" /><title>Visual Defect Page</title></head>
<body style="background:#fff;color:#111827;margin:0;padding:16px;">
  <h1>Visual QA Test</h1>
  <img id="missing-img" src="/does-not-exist.png" alt="Broken asset" />
  <button id="covered-btn" type="button" style="position:relative;width:120px;height:40px;">
    Pay Now
  </button>
  <div id="modal-blocker"
    style="position:relative;margin-top:-40px;width:140px;height:44px;background:rgba(0,0,0,0.4);">
    Banner
  </div>
</body>
</html>"""
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
                return

            if self.path == "/api/health":
                payload = {"status": "ok", "traceparent": incoming_tp}
                status_code = 200
            elif self.path == "/api/items":
                payload = {"items": [{"id": 42, "name": "widget"}], "traceparent": incoming_tp}
                status_code = 200
            elif self.path == "/api/orders" and method == "POST":
                payload = {"order_id": "ord-99", "status": "created", "traceparent": incoming_tp}
                status_code = 201
            elif self.path == "/api/orders/ord-99":
                payload = {"order_id": "ord-99", "total": 19.99, "traceparent": incoming_tp}
                status_code = 200
            elif self.path == "/api/secret-check":
                payload = {"ok": True}
                status_code = 200
            else:
                payload = {"error": "not found"}
                status_code = 404

            raw = json.dumps(payload).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json")
            if incoming_tp:
                self.send_header("traceparent", incoming_tp)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            self._handle("GET")

        def do_POST(self) -> None:
            self._handle("POST")

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    tracker.base_url = f"http://127.0.0.1:{port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield tracker
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)
