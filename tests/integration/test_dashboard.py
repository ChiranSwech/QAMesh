"""End-to-end integration tests for Phase 3 Dashboard Server, Static Export, and UI."""

from __future__ import annotations

import functools
import http.client
import json
import re
import threading
from datetime import UTC, datetime, timedelta
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from qamesh.cli.app import app
from qamesh.core.config import ExecutionConfig, QAMeshConfig, StorageConfig
from qamesh.core.events import (
    EventSchemaV1,
    EventStatus,
    EvidenceKind,
    LayerType,
    RunRecord,
    RunStatus,
)
from qamesh.core.events.schema_v1 import new_trace_id
from qamesh.core.execution import ExecutionRunner
from qamesh.core.plugins import PluginRegistry
from qamesh.core.storage import SQLiteStore
from qamesh.dashboard import create_dashboard_server
from qamesh.dashboard import exporter as dashboard_exporter

cli_runner = CliRunner()
_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]")


@pytest.mark.integration
def test_dashboard_run_api_uses_cursor_pages_and_database_filters(
    tmp_path: Path,
    phase1_registry: PluginRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "data" / "paged.db"
    artifact_path = tmp_path / "artifacts"
    cfg = QAMeshConfig(
        project_name="paged-dashboard",
        environment="test",
        storage=StorageConfig(sqlite_path=db_path),
        execution=ExecutionConfig(artifacts_dir=artifact_path),
    )
    run_id = "paged-run"
    trace_id = new_trace_id()
    started = datetime.now(UTC)
    run = RunRecord(
        run_id=run_id,
        project_name=cfg.project_name,
        environment=cfg.environment,
        engines=["dummy"],
        status=RunStatus.PASSED,
        trace_id=trace_id,
        started_at=started,
        ended_at=started + timedelta(seconds=3),
        total_events=3,
        passed_events=3,
    )
    events = [
        EventSchemaV1(
            run_id=run_id,
            trace_id=trace_id,
            engine_name="dummy",
            layer=layer,
            suite_name="paged-suite",
            test_case=f"test_{layer.value}",
            status=EventStatus.PASSED,
            started_at=started + timedelta(seconds=index),
            ended_at=started + timedelta(seconds=index, milliseconds=1),
            duration_ms=1,
            owner="payments",
        )
        for index, layer in enumerate((LayerType.API, LayerType.WEB, LayerType.API))
    ]
    store = SQLiteStore(db_path)
    store.initialize()
    store.create_run(run)
    store.save_events(events)
    plan = (
        store._connection()
        .execute(
            "EXPLAIN QUERY PLAN SELECT * FROM events WHERE run_id = ? "
            "ORDER BY started_at ASC, event_id ASC LIMIT ?",
            (run_id, 1),
        )
        .fetchall()
    )
    assert any("idx_events_run_started_event" in str(row[3]) for row in plan)
    aggregate = store.get_run_aggregate_summary(run_id)
    assert sum(item["total"] for item in aggregate["layers"]) == 3
    assert aggregate["event_facets"]["owners"] == ["payments"]
    store.close()

    server = create_dashboard_server(
        cfg,
        host="127.0.0.1",
        port=0,
        root_dir=tmp_path,
        registry=phase1_registry,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        detail_response = httpx.get(f"{server.url}/api/runs/{run_id}?limit=1", timeout=5.0)
        assert detail_response.status_code == 200
        detail = detail_response.json()
        assert len(detail["events"]) == 1
        assert detail["event_page"]["total_count"] == 3
        assert detail["event_page"]["next_cursor"]
        assert detail["report"]["spans"] == []
        assert detail["event_facets"]["layers"] == ["api", "web"]
        monkeypatch.setattr(dashboard_exporter, "LARGE_RUN_AGGREGATE_THRESHOLD", 3)
        aggregate_detail_response = httpx.get(
            f"{server.url}/api/runs/{run_id}?limit=1", timeout=5.0
        )
        assert aggregate_detail_response.status_code == 200
        aggregate_detail = aggregate_detail_response.json()
        assert aggregate_detail["report_scope"] == "aggregate"
        assert aggregate_detail["report"]["spans"] == []
        assert aggregate_detail["report"]["layers"]
        assert sum(layer["total"] for layer in aggregate_detail["report"]["layers"]) == 3
        assert len(aggregate_detail["events"]) == 1
        assert aggregate_detail["event_facets"]["owners"] == ["payments"]
        focused = httpx.get(
            f"{server.url}/api/runs/{run_id}",
            params={"limit": 100, "event_id": events[1].event_id},
            timeout=5.0,
        )
        assert focused.status_code == 200
        assert focused.json()["focus_event_id"] == events[1].event_id
        assert [item["event_id"] for item in focused.json()["events"]] == [events[1].event_id]
        assert (
            httpx.get(
                f"{server.url}/api/runs/{run_id}?limit=1&cursor=broken", timeout=5.0
            ).status_code
            == 400
        )

        page_response = httpx.get(
            f"{server.url}/api/runs/{run_id}/events",
            params={"limit": 10, "layer": "web", "owner": "payments"},
            timeout=5.0,
        )
        assert page_response.status_code == 200
        page = page_response.json()
        assert len(page["events"]) == 1
        assert page["events"][0]["layer"] == "web"
        assert page["event_page"]["total_count"] == 1
        assert (
            httpx.get(
                f"{server.url}/api/runs/{run_id}/events",
                params={"limit": 1, "layer": "web", "cursor": detail["event_page"]["next_cursor"]},
                timeout=5.0,
            ).status_code
            == 400
        )
        assert (
            httpx.get(f"{server.url}/api/runs/{run_id}?limit=1001", timeout=5.0).status_code == 400
        )
    finally:
        server.shutdown()
        server.close()
        thread.join(timeout=5)


def _seed_cross_layer_run(
    tmp_path: Path,
    base_url: str,
    registry: PluginRegistry,
) -> tuple[Path, str, str, str, str]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    cfg_path = tmp_path / "qamesh.yaml"
    db_path = tmp_path / "data" / "qamesh.db"
    artifacts_dir = tmp_path / "artifacts"
    cfg_path.write_text(
        f"""
version: "1"
project_name: dashboard-e2e
environment: test
storage:
  sqlite_path: "{db_path.as_posix()}"
execution:
  artifacts_dir: "{artifacts_dir.as_posix()}"
engines:
  api:
    enabled: true
    options:
      mode: httpx
      base_url: "{base_url}"
      default_headers:
        Authorization: "Bearer dashboard-secret-value"
      requests:
        - name: health_pass
          method: GET
          url: "/api/health"
          expected_status: 200
        - name: expected_status_fail
          method: GET
          url: "/api/health"
          expected_status: 418
  playwright:
    enabled: true
    options:
      mode: native
      browser: chromium
      headless: true
      base_url: "{base_url}"
      capture_screenshot: always
      capture_trace: always
      scenarios:
        - name: demo_home_ui
          actions:
            - action: goto
              url: "/"
            - action: assert_text
              selector: "#items"
              text: "widget:"
""",
        encoding="utf-8",
    )

    cfg = QAMeshConfig(
        project_name="dashboard-e2e",
        environment="test",
        storage=StorageConfig(sqlite_path=db_path),
        execution=ExecutionConfig(artifacts_dir=artifacts_dir),
    )
    store = SQLiteStore(db_path)
    store.initialize()
    try:
        runner = ExecutionRunner(config=cfg, registry=registry, store=store)
        run_record, events = runner.run(
            engines=["api", "playwright"],
            suite_name="dash-suite",
            engine_options_override={
                "api": {
                    "mode": "httpx",
                    "base_url": base_url,
                    "default_headers": {"Authorization": "Bearer dashboard-secret-value"},
                    "requests": [
                        {
                            "name": "health_pass",
                            "method": "GET",
                            "url": "/api/health",
                            "expected_status": 200,
                        },
                        {
                            "name": "expected_status_fail",
                            "method": "GET",
                            "url": "/api/health",
                            "expected_status": 418,
                        },
                    ],
                },
                "playwright": {
                    "mode": "native",
                    "browser": "chromium",
                    "headless": True,
                    "base_url": base_url,
                    "capture_screenshot": "always",
                    "capture_trace": "always",
                    "scenarios": [
                        {
                            "name": "demo_home_ui",
                            "actions": [
                                {"action": "goto", "url": "/"},
                                {"action": "assert_text", "selector": "#items", "text": "widget:"},
                            ],
                        }
                    ],
                },
            },
        )
    finally:
        store.close()

    failed_ev = next(ev for ev in events if ev.status.value == "failed")
    shot_ref = next(
        ref for ev in events for ref in ev.evidence if ref.kind == EvidenceKind.SCREENSHOT
    )
    net_ref = next(
        ref
        for ev in events
        if ev.layer.value == "api"
        for ref in ev.evidence
        if ref.kind == EvidenceKind.NETWORK
    )
    return (
        cfg_path,
        run_record.run_id,
        run_record.trace_id,
        failed_ev.event_id,
        (f"{shot_ref.evidence_id}|{net_ref.evidence_id}"),
    )


@pytest.mark.integration
def test_dashboard_server_api_evidence_and_live_ui(
    tmp_path: Path,
    local_test_server: Any,
    phase1_registry: PluginRegistry,
) -> None:
    from playwright.sync_api import sync_playwright

    cfg_path, run_id, trace_id, failed_event_id, ev_pair = _seed_cross_layer_run(
        tmp_path,
        local_test_server.base_url,
        phase1_registry,
    )
    shot_id, net_id = ev_pair.split("|")

    from qamesh.core.config import load_config

    cfg = load_config(config_path=cfg_path)
    server = create_dashboard_server(
        cfg,
        host="127.0.0.1",
        port=0,
        root_dir=tmp_path,
        registry=phase1_registry,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        health = httpx.get(f"{server.url}/api/health", timeout=5.0)
        assert health.status_code == 200
        health_json = health.json()
        assert health_json["status"] == "ok"
        assert health_json["assets_ready"] is True

        overview = httpx.get(f"{server.url}/api/overview", timeout=5.0)
        assert overview.status_code == 200
        assert "dashboard-secret-value" not in overview.text
        assert overview.json()["trends"]["total_runs"] == 1

        run_detail = httpx.get(f"{server.url}/api/runs/{run_id}", timeout=5.0)
        assert run_detail.status_code == 200
        assert len(run_detail.json()["events"]) == 3
        paged_detail = httpx.get(
            f"{server.url}/api/runs/{run_id}?limit=1",
            timeout=5.0,
        )
        assert paged_detail.status_code == 200
        first_page = paged_detail.json()
        assert len(first_page["events"]) == 1
        assert first_page["event_page"]["total_count"] == 3
        assert first_page["event_page"]["next_cursor"]
        assert first_page["report"]["spans"] == []
        assert first_page["event_facets"]["layers"] == ["api", "web"]
        second_page = httpx.get(
            f"{server.url}/api/runs/{run_id}/events?limit=1&cursor="
            f"{first_page['event_page']['next_cursor']}",
            timeout=5.0,
        )
        assert second_page.status_code == 200
        assert len(second_page.json()["events"]) == 1
        assert second_page.json()["event_page"]["total_count"] == 3
        assert "evidence_excerpts" in second_page.json()
        filtered_page = httpx.get(
            f"{server.url}/api/runs/{run_id}/events?limit=10&layer=web",
            timeout=5.0,
        )
        assert filtered_page.status_code == 200
        assert all(event["layer"] == "web" for event in filtered_page.json()["events"])
        assert (
            httpx.get(f"{server.url}/api/runs/{run_id}?limit=1001", timeout=5.0).status_code == 400
        )

        trace_detail = httpx.get(f"{server.url}/api/traces/{trace_id}", timeout=5.0)
        assert trace_detail.status_code == 200
        assert sorted(trace_detail.json()["correlated"]["layers_present"]) == ["api", "web"]

        failure_detail = httpx.get(f"{server.url}/api/failures/{failed_event_id}", timeout=5.0)
        assert failure_detail.status_code == 200
        assert failure_detail.json()["confirmed_facts"]["status"] == "failed"

        shot_resp = httpx.get(f"{server.url}/api/evidence/{shot_id}", timeout=5.0)
        assert shot_resp.status_code == 200
        assert shot_resp.headers["content-type"].startswith("image/png")
        assert shot_resp.content.startswith(b"\x89PNG")

        net_resp = httpx.get(f"{server.url}/api/evidence/{net_id}", timeout=5.0)
        assert net_resp.status_code == 200
        assert "dashboard-secret-value" not in net_resp.text
        assert "***REDACTED***" in net_resp.text

        assert httpx.get(f"{server.url}/api/runs/missing-id", timeout=5.0).status_code == 404
        assert httpx.get(f"{server.url}/api/evidence/missing-id", timeout=5.0).status_code == 404

        conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
        conn.request("GET", "/../../pyproject.toml")
        traversal_resp = conn.getresponse()
        traversal_resp.read()
        conn.close()
        assert traversal_resp.status == 403

        # Verify built React + ECharts UI renders live telemetry cleanly in headless Chromium
        console_errors: list[str] = []
        page_errors: list[str] = []
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.on(
                "console",
                lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
            )
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            page.goto(server.url, wait_until="networkidle")
            page.locator("text=QAMesh Observability").wait_for(state="visible")
            page.locator("text=LIVE SERVER").wait_for(state="visible")
            page.locator(f"button:has-text('{run_id}')").click()
            page.locator("text=Execution & Span Timeline").wait_for(state="visible")
            page.locator("canvas").first.wait_for(state="visible", timeout=5000)
            assert page.locator("canvas").count() >= 1

            # Inspect the Playwright web event to confirm screenshot preview loads
            page.locator("tr:has-text('demo_home_ui')").click()
            img = page.locator(".shot-preview img")
            img.wait_for(state="visible")
            page.wait_for_function(
                "() => { const el = document.querySelector('.shot-preview img'); "
                "return Boolean(el && el.complete && el.naturalWidth > 0); }",
                timeout=5000,
            )
            natural_w = img.evaluate("el => el.naturalWidth")
            assert natural_w > 0
            browser.close()

        assert console_errors == []
        assert page_errors == []
    finally:
        server.shutdown()
        server.close()
        thread.join(timeout=2.0)


@pytest.mark.integration
def test_static_bundle_export_and_offline_ui_rendering(
    tmp_path: Path,
    local_test_server: Any,
    phase1_registry: PluginRegistry,
) -> None:
    from playwright.sync_api import sync_playwright

    cfg_path, run_id, trace_id, failed_event_id, _ = _seed_cross_layer_run(
        tmp_path / "workspace",
        local_test_server.base_url,
        phase1_registry,
    )
    export_dir = tmp_path / "static-bundle"

    res = cli_runner.invoke(
        app,
        [
            "report",
            "export",
            "--config",
            str(cfg_path),
            "--out",
            str(export_dir),
            "--json",
        ],
    )
    assert res.exit_code == 0, res.output
    summary = json.loads(res.stdout)
    assert summary["assets_bundled"] is True
    assert summary["runs_exported"] == 1
    assert summary["traces_exported"] == 1
    assert summary["failures_exported"] == 1
    assert summary["artifacts_copied"] >= 3
    assert (export_dir / "summary.md").is_file()
    assert (export_dir / "README.md").is_file()
    team_summary = (export_dir / "summary.md").read_text(encoding="utf-8")
    bundle_readme = (export_dir / "README.md").read_text(encoding="utf-8")
    assert "# QAMesh Team Summary" in team_summary
    assert "[Interactive dashboard](index.html)" in team_summary
    assert "binary image contents are not automatically scrubbed" in bundle_readme

    assert (export_dir / "index.html").is_file()
    manifest = json.loads((export_dir / "data" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["static_mode"] is True
    assert (export_dir / "data" / "runs" / f"{run_id}.json").is_file()
    assert (export_dir / "data" / "traces" / f"{trace_id}.json").is_file()
    assert (export_dir / "data" / "failures" / f"{failed_event_id}.json").is_file()

    # Confirm zero raw secrets exist anywhere inside exported JSON files
    for json_file in export_dir.rglob("*.json"):
        text = json_file.read_text(encoding="utf-8")
        assert "dashboard-secret-value" not in text

    # Serve exported static directory using a plain static server (no /api/* backend)
    handler = functools.partial(SimpleHTTPRequestHandler, directory=str(export_dir))

    class _QuietHandler(SimpleHTTPRequestHandler):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, directory=str(export_dir), **kwargs)

        def log_message(self, format: str, *args: Any) -> None:
            return None

    del handler
    static_httpd = ThreadingHTTPServer(("127.0.0.1", 0), _QuietHandler)
    port = int(static_httpd.server_address[1])
    t = threading.Thread(target=static_httpd.serve_forever, daemon=True)
    t.start()
    try:
        page_errors: list[str] = []
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1280, "height": 800})
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.goto(f"http://127.0.0.1:{port}/", wait_until="networkidle")
            page.locator("text=STATIC EXPORT").wait_for(state="visible")
            page.locator(f"button:has-text('{run_id}')").click()
            page.locator("text=Evidence & Trace Inspector").wait_for(state="visible")
            browser.close()
        assert page_errors == []
    finally:
        static_httpd.shutdown()
        static_httpd.server_close()
        t.join(timeout=2.0)


@pytest.mark.integration
def test_report_cli_help() -> None:
    serve_help = cli_runner.invoke(app, ["report", "serve", "--help"])
    assert serve_help.exit_code == 0
    serve_text = _ANSI_ESCAPE_RE.sub("", serve_help.stdout)
    assert "--host" in serve_text
    assert "--port" in serve_text

    export_help = cli_runner.invoke(app, ["report", "export", "--help"])
    assert export_help.exit_code == 0
    export_text = _ANSI_ESCAPE_RE.sub("", export_help.stdout)
    assert "--out" in export_text
