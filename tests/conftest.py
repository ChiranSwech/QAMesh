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
from qamesh.engines.api import ApiEnginePlugin
from qamesh.engines.dummy import DummyEnginePlugin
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
