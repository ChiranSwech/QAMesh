"""Lightweight stdlib HTTP server serving QAMesh API telemetry and dashboard assets."""

from __future__ import annotations

import json
import mimetypes
import urllib.parse
from collections.abc import Sequence
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from qamesh import __version__
from qamesh.core.config import QAMeshConfig, redact_secrets, redact_text
from qamesh.core.events import redact_event, resolve_evidence_file
from qamesh.core.execution.context import compute_file_sha256
from qamesh.core.http_security import (
    is_allowed_host,
    is_allowed_origin,
    validate_http_bind_security,
    verify_bearer_authorization,
)
from qamesh.core.plugins import PluginRegistry, build_default_registry
from qamesh.core.reporting import (
    analyze_flakiness,
    compute_quality_trends,
    inspect_failure_event,
)
from qamesh.core.reporting.reports import read_evidence_excerpt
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
    auth_token: str | None = None,
    allow_insecure_remote: bool = False,
    allowed_origins: Sequence[str] = (),
    allowed_hosts: Sequence[str] = (),
) -> DashboardServer:
    """Create a ThreadingHTTPServer serving live SQLite telemetry and dashboard UI."""
    effective_allow_insecure = allow_insecure_remote or cfg.mcp.allow_insecure_remote
    merged_origins = tuple([*cfg.mcp.allowed_origins, *allowed_origins])
    merged_hosts = tuple([*cfg.mcp.allowed_hosts, *allowed_hosts])
    resolved_token = validate_http_bind_security(
        host=host,
        auth_token=auth_token,
        allow_insecure_remote=effective_allow_insecure,
        allowed_hosts=merged_hosts,
        environment=cfg.environment,
        service_name="QAMesh Dashboard server",
    )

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

        def _send_json(
            self,
            payload: Any,
            status: HTTPStatus = HTTPStatus.OK,
            *,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            raw = json.dumps(payload, indent=2, default=str).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in (extra_headers or {}).items():
                self.send_header(k, v)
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

        def _authorize_request(self, *, require_auth: bool = True) -> bool:
            host_hdr = self.headers.get("Host")
            if not is_allowed_host(
                host_hdr,
                bound_host=host,
                extra_allowed_hosts=merged_hosts,
            ):
                self._send_json({"error": "Invalid Host header"}, HTTPStatus.MISDIRECTED_REQUEST)
                return False

            origin_hdr = self.headers.get("Origin")
            if not is_allowed_origin(
                origin_hdr,
                host_header=host_hdr,
                bound_host=host,
                extra_allowed_origins=merged_origins,
            ):
                self._send_json({"error": "Forbidden Origin header"}, HTTPStatus.FORBIDDEN)
                return False

            if (
                require_auth
                and resolved_token is not None
                and not verify_bearer_authorization(
                    self.headers.get("Authorization"),
                    resolved_token,
                )
            ):
                self._send_json(
                    {"error": "Unauthorized"},
                    HTTPStatus.UNAUTHORIZED,
                    extra_headers={"WWW-Authenticate": "Bearer"},
                )
                return False

            return True

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            query = urllib.parse.parse_qs(parsed.query)
            if not self._authorize_request(require_auth=path.startswith("/api/")):
                return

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

                if path.startswith("/api/runs/") and path.endswith("/events"):
                    run_id = urllib.parse.unquote(
                        path.removeprefix("/api/runs/").removesuffix("/events")
                    ).strip("/")
                    if store.get_run(run_id) is None:
                        self._send_json(
                            {"error": f"Run '{run_id}' not found"}, HTTPStatus.NOT_FOUND
                        )
                        return
                    cursor = (query.get("cursor") or [None])[0]
                    try:
                        page = store.list_events_page(
                            run_id,
                            limit=limit,
                            cursor=cursor,
                            statuses=query.get("status", []),
                            tags=query.get("tag", []),
                            owners=query.get("owner", []),
                            priorities=query.get("priority", []),
                            modules=query.get("module", []),
                            features=query.get("feature", []),
                            layers=query.get("layer", []),
                            engines=query.get("engine", []),
                            query=(query.get("q") or [None])[0],
                        )
                    except ValueError as exc:
                        self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                        return
                    excerpts: dict[str, Any] = {}
                    urls: dict[str, str] = {}
                    for event in page.items:
                        for ref in event.evidence:
                            excerpts[ref.evidence_id] = read_evidence_excerpt(
                                ref,
                                max_bytes=32768,
                                root_dir=resolved_root,
                                allowed_dirs=(resolved_artifacts, resolved_root),
                            ).model_dump(mode="json")
                            urls[ref.evidence_id] = f"/api/evidence/{ref.evidence_id}"
                    self._send_json(
                        {
                            "events": [
                                redact_event(event, sanitize_paths=True).model_dump(mode="json")
                                for event in page.items
                            ],
                            "event_page": {
                                "limit": limit,
                                "total_count": page.total_count,
                                "next_cursor": page.next_cursor,
                                "cursor": cursor,
                            },
                            "evidence_excerpts": excerpts,
                            "evidence_urls": urls,
                        }
                    )
                    return

                if path.startswith("/api/runs/"):
                    run_id = urllib.parse.unquote(path.removeprefix("/api/runs/")).strip("/")
                    try:
                        event_limit = int((query.get("limit") or ["100"])[0])
                        if not 1 <= event_limit <= 1000:
                            raise ValueError
                    except ValueError:
                        self._send_json(
                            {"error": "Event page limit must be between 1 and 1000"},
                            HTTPStatus.BAD_REQUEST,
                        )
                        return
                    try:
                        payload = build_run_detail_payload(
                            store,
                            run_id,
                            root_dir=resolved_root,
                            allowed_dirs=(resolved_artifacts, resolved_root),
                            event_limit=event_limit,
                            event_cursor=(query.get("cursor") or [None])[0],
                            event_filters={
                                "statuses": query.get("status", []),
                                "tags": query.get("tag", []),
                                "owners": query.get("owner", []),
                                "priorities": query.get("priority", []),
                                "modules": query.get("module", []),
                                "features": query.get("feature", []),
                                "layers": query.get("layer", []),
                                "engines": query.get("engine", []),
                                "event_id": (query.get("event_id") or [None])[0],
                                "query": (query.get("q") or [None])[0],
                            },
                        )
                    except ValueError as exc:
                        self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                        return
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
                    payload = build_trace_detail_payload(
                        store,
                        trace_id,
                        root_dir=resolved_root,
                        allowed_dirs=(resolved_artifacts, resolved_root),
                    )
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
                        inspection = inspect_failure_event(
                            store,
                            event_id=event_id,
                            root_dir=resolved_root,
                            allowed_dirs=(resolved_artifacts, resolved_root),
                        )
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
                    raw_candidate = Path(ref.path)
                    if not raw_candidate.is_absolute():
                        raw_candidate = resolved_root / raw_candidate
                    try:
                        direct_exists = raw_candidate.is_file()
                    except OSError:
                        direct_exists = False
                    if direct_exists and not is_safe_evidence_path(
                        raw_candidate,
                        artifacts_dir=resolved_artifacts,
                        root_dir=resolved_root,
                    ):
                        self._send_json(
                            {"error": "Evidence path outside allowed workspace"},
                            HTTPStatus.FORBIDDEN,
                        )
                        return
                    file_path = resolve_evidence_file(
                        ref,
                        root_dir=resolved_root,
                        allowed_dirs=(resolved_artifacts, resolved_root),
                    )
                    if file_path is None:
                        anchor = raw_candidate.parent
                        while anchor != anchor.parent:
                            try:
                                if anchor.exists():
                                    break
                            except OSError:
                                pass
                            anchor = anchor.parent
                        try:
                            anchor_exists = anchor.exists()
                        except OSError:
                            anchor_exists = False
                        if anchor_exists and not is_safe_evidence_path(
                            anchor,
                            artifacts_dir=resolved_artifacts,
                            root_dir=resolved_root,
                        ):
                            self._send_json(
                                {"error": "Evidence path outside allowed workspace"},
                                HTTPStatus.FORBIDDEN,
                            )
                            return
                        self._send_json(
                            {"error": "Evidence file missing on disk"},
                            HTTPStatus.NOT_FOUND,
                        )
                        return
                    if ref.sha256 is not None:
                        try:
                            if compute_file_sha256(file_path) != ref.sha256:
                                self._send_json(
                                    {"error": "Evidence SHA-256 integrity mismatch"},
                                    HTTPStatus.CONFLICT,
                                )
                                return
                        except OSError:
                            self._send_json(
                                {"error": "Unable to read evidence for integrity check"},
                                HTTPStatus.INTERNAL_SERVER_ERROR,
                            )
                            return

                    if "json" in ref.media_type.lower() or file_path.suffix.lower() == ".json":
                        raw_text = file_path.read_text(encoding="utf-8", errors="replace")
                        try:
                            parsed_json = json.loads(raw_text)
                            redacted = redact_secrets(parsed_json)
                            self._send_json(redacted)
                            return
                        except Exception:
                            self._send_bytes(
                                redact_text(raw_text).encode("utf-8"),
                                content_type="text/plain; charset=utf-8",
                            )
                            return

                    guessed_ct, _ = mimetypes.guess_type(str(file_path))
                    content_type = ref.media_type or guessed_ct or "application/octet-stream"
                    lower_ct = content_type.lower()
                    if (
                        lower_ct.startswith("text/")
                        or "xml" in lower_ct
                        or "javascript" in lower_ct
                        or file_path.suffix.lower()
                        in {
                            ".log",
                            ".txt",
                            ".md",
                            ".yaml",
                            ".yml",
                            ".ndjson",
                            ".har",
                            ".xml",
                            ".csv",
                            ".py",
                            ".ts",
                            ".js",
                            ".html",
                        }
                    ):
                        sanitized_text = redact_text(
                            file_path.read_text(encoding="utf-8", errors="replace")
                        )
                        self._send_bytes(
                            sanitized_text.encode("utf-8"),
                            content_type=(
                                content_type
                                if "charset=" in lower_ct
                                else f"{content_type}; charset=utf-8"
                            ),
                        )
                        return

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
