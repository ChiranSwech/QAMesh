"""Lightweight stdlib HTTP server serving QAMesh API telemetry and dashboard assets."""

from __future__ import annotations

import json
import mimetypes
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from qamesh import __version__
from qamesh.core.config import QAMeshConfig, redact_secrets
from qamesh.core.plugins import PluginRegistry, build_default_registry
from qamesh.core.reporting import (
    analyze_flakiness,
    compute_quality_trends,
    inspect_failure_event,
)
from qamesh.core.storage import SQLiteStore
from qamesh.dashboard.exporter import (
    build_dashboard_overview,
    build_run_detail_payload,
    build_trace_detail_payload,
    is_safe_evidence_path,
    render_fallback_html,
    resolve_dashboard_assets_dir,
)


class DashboardServer:
    """Managed HTTP server exposing `/api/*` endpoints and optional Vite UI assets."""

    def __init__(
        self,
        *,
        httpd: ThreadingHTTPServer,
        host: str,
        port: int,
        assets_dir: Path | None,
    ) -> None:
        self._httpd = httpd
        self.host = host
        self.port = port
        self.assets_dir = assets_dir

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def serve_forever(self) -> None:
        self._httpd.serve_forever()

    def shutdown(self) -> None:
        self._httpd.shutdown()

    def close(self) -> None:
        self._httpd.server_close()


def _fallback_html(assets_ready_hint: str) -> bytes:
    body = (
        f"<p>{assets_ready_hint}</p>\n"
        "    <p>API endpoints: "
        '<a href="/api/health">/api/health</a>, '
        '<a href="/api/overview">/api/overview</a>, '
        '<a href="/api/runs">/api/runs</a>, '
        '<a href="/api/trends">/api/trends</a></p>'
    )
    return render_fallback_html(
        "QAMesh Dashboard Server",
        "QAMesh Report API Running",
        body,
    ).encode("utf-8")


def create_dashboard_server(
    cfg: QAMeshConfig,
    *,
    host: str = "127.0.0.1",
    port: int = 8780,
    assets_dir: Path | None = None,
    root_dir: Path | None = None,
    registry: PluginRegistry | None = None,
) -> DashboardServer:
    """Create a ThreadingHTTPServer serving live SQLite telemetry and dashboard UI."""
    resolved_root = (root_dir or Path.cwd()).resolve()
    resolved_db = (
        cfg.storage.sqlite_path
        if cfg.storage.sqlite_path.is_absolute()
        else (resolved_root / cfg.storage.sqlite_path).resolve()
    )
    resolved_artifacts = (
        cfg.execution.artifacts_dir
        if cfg.execution.artifacts_dir.is_absolute()
        else (resolved_root / cfg.execution.artifacts_dir).resolve()
    )
    resolved_assets = resolve_dashboard_assets_dir(assets_dir)
    resolved_registry = registry or build_default_registry(load_entrypoints=True)

    # Ensure DB schema exists before handling requests.
    init_store = SQLiteStore(resolved_db)
    init_store.initialize()
    init_store.close()

    class _DashboardHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return None

        def _send_json(self, payload: Any, status: HTTPStatus = HTTPStatus.OK) -> None:
            raw = json.dumps(payload, indent=2, default=str).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(raw)

        def _send_bytes(
            self,
            data: bytes,
            *,
            content_type: str,
            status: HTTPStatus = HTTPStatus.OK,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            query = urllib.parse.parse_qs(parsed.query)

            if path == "/api/health":
                self._send_json(
                    {
                        "status": "ok",
                        "qamesh_version": __version__,
                        "assets_ready": resolved_assets is not None,
                    }
                )
                return

            if path.startswith("/api/"):
                self._handle_api(path, query)
                return

            self._handle_static(path)

        def _handle_api(self, path: str, query: dict[str, list[str]]) -> None:
            store = SQLiteStore(resolved_db)
            store.initialize()
            try:
                limit_raw = (query.get("limit") or ["50"])[0]
                try:
                    limit = max(1, min(500, int(limit_raw)))
                except ValueError:
                    self._send_json({"error": "Invalid limit parameter"}, HTTPStatus.BAD_REQUEST)
                    return

                if path == "/api/overview":
                    self._send_json(
                        build_dashboard_overview(cfg, store, resolved_registry, limit=limit)
                    )
                    return

                if path == "/api/runs":
                    runs = store.list_runs(limit=limit)
                    self._send_json({"runs": [r.model_dump(mode="json") for r in runs]})
                    return

                if path == "/api/trends":
                    trends = compute_quality_trends(store, limit=limit)
                    self._send_json(trends.model_dump(mode="json"))
                    return

                if path == "/api/flakiness":
                    flakiness = analyze_flakiness(store, limit=limit)
                    self._send_json(flakiness.model_dump(mode="json"))
                    return

                if path.startswith("/api/runs/"):
                    run_id = urllib.parse.unquote(path.removeprefix("/api/runs/")).strip("/")
                    payload = build_run_detail_payload(store, run_id)
                    if payload is None:
                        self._send_json(
                            {"error": f"Run '{run_id}' not found"},
                            HTTPStatus.NOT_FOUND,
                        )
                        return
                    self._send_json(payload)
                    return

                if path.startswith("/api/traces/"):
                    trace_id = urllib.parse.unquote(path.removeprefix("/api/traces/")).strip("/")
                    payload = build_trace_detail_payload(store, trace_id)
                    if payload is None:
                        self._send_json(
                            {"error": f"Trace '{trace_id}' not found"},
                            HTTPStatus.NOT_FOUND,
                        )
                        return
                    self._send_json(payload)
                    return

                if path.startswith("/api/failures/"):
                    event_id = urllib.parse.unquote(path.removeprefix("/api/failures/")).strip("/")
                    try:
                        inspection = inspect_failure_event(store, event_id=event_id)
                    except ValueError as exc:
                        self._send_json({"error": str(exc)}, HTTPStatus.NOT_FOUND)
                        return
                    self._send_json(inspection.model_dump(mode="json"))
                    return

                if path.startswith("/api/evidence/"):
                    ev_id = urllib.parse.unquote(path.removeprefix("/api/evidence/")).strip("/")
                    ref = store.get_evidence(ev_id)
                    if ref is None:
                        self._send_json(
                            {"error": f"Evidence '{ev_id}' not found"},
                            HTTPStatus.NOT_FOUND,
                        )
                        return
                    file_path = Path(ref.path)
                    if not file_path.is_absolute():
                        file_path = (resolved_root / file_path).resolve()
                    if not is_safe_evidence_path(
                        file_path,
                        artifacts_dir=resolved_artifacts,
                        root_dir=resolved_root,
                    ):
                        self._send_json(
                            {"error": "Evidence path outside allowed workspace"},
                            HTTPStatus.FORBIDDEN,
                        )
                        return
                    if not file_path.is_file():
                        self._send_json(
                            {"error": "Evidence file missing on disk"},
                            HTTPStatus.NOT_FOUND,
                        )
                        return

                    if "json" in ref.media_type.lower() or file_path.suffix.lower() == ".json":
                        try:
                            parsed_json = json.loads(
                                file_path.read_text(encoding="utf-8", errors="replace")
                            )
                            redacted = redact_secrets(parsed_json)
                            self._send_json(redacted)
                            return
                        except Exception:
                            pass

                    guessed_ct, _ = mimetypes.guess_type(str(file_path))
                    content_type = ref.media_type or guessed_ct or "application/octet-stream"
                    self._send_bytes(file_path.read_bytes(), content_type=content_type)
                    return

                self._send_json({"error": f"Unknown API endpoint '{path}'"}, HTTPStatus.NOT_FOUND)
            finally:
                store.close()

        def _handle_static(self, path: str) -> None:
            if resolved_assets is None:
                self._send_bytes(
                    _fallback_html("Compiled Vite dashboard assets were not found."),
                    content_type="text/html; charset=utf-8",
                )
                return

            rel = path.lstrip("/") or "index.html"
            candidate = (resolved_assets / rel).resolve()
            if not (candidate == resolved_assets or resolved_assets in candidate.parents):
                self._send_json({"error": "Forbidden"}, HTTPStatus.FORBIDDEN)
                return

            if not candidate.is_file():
                # SPA route fallback for paths without explicit static asset extensions.
                if "." not in Path(rel).name:
                    candidate = resolved_assets / "index.html"
                else:
                    self._send_json({"error": f"Asset '{rel}' not found"}, HTTPStatus.NOT_FOUND)
                    return

            guessed_ct, _ = mimetypes.guess_type(str(candidate))
            content_type = guessed_ct or "application/octet-stream"
            if candidate.suffix == ".html":
                content_type = "text/html; charset=utf-8"
            elif candidate.suffix == ".js":
                content_type = "application/javascript; charset=utf-8"
            elif candidate.suffix == ".css":
                content_type = "text/css; charset=utf-8"
            self._send_bytes(candidate.read_bytes(), content_type=content_type)

    httpd = ThreadingHTTPServer((host, port), _DashboardHandler)
    bound_host, bound_port = httpd.server_address[0], int(httpd.server_address[1])
    return DashboardServer(
        httpd=httpd,
        host=str(bound_host),
        port=bound_port,
        assets_dir=resolved_assets,
    )
