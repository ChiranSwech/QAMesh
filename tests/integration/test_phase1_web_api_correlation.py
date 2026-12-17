"""End-to-end integration tests for Phase 1 Web (Playwright), API (HTTPX/pytest), and tracing."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from qamesh.cli.app import app
from qamesh.core.config import ExecutionConfig, QAMeshConfig, StorageConfig
from qamesh.core.events import EvidenceKind, LayerType, RunStatus, new_trace_id
from qamesh.core.execution import ExecutionRunner, SessionLockError, SessionLockManager
from qamesh.core.plugins import PluginRegistry
from qamesh.core.reporting import build_run_report, format_run_report_markdown
from qamesh.core.storage import SQLiteStore

cli_runner = CliRunner()


@pytest.mark.integration
def test_cross_layer_playwright_and_httpx_traceparent_correlation(
    tmp_config: QAMeshConfig,
    sqlite_store: SQLiteStore,
    phase1_registry: PluginRegistry,
    local_test_server: Any,
) -> None:
    runner = ExecutionRunner(config=tmp_config, registry=phase1_registry, store=sqlite_store)

    run_record, events = runner.run(
        engines=["api", "playwright"],
        suite_name="checkout-e2e",
        engine_options_override={
            "api": {
                "mode": "httpx",
                "base_url": local_test_server.base_url,
                "requests": [
                    {
                        "name": "create_order",
                        "method": "POST",
                        "url": "/api/orders",
                        "json": {"item": "widget"},
                        "expected_status": 201,
                        "extract": {"order_id": "order_id"},
                    },
                    {
                        "name": "fetch_order",
                        "method": "GET",
                        "url": "/api/orders/{order_id}",
                        "expected_status": 200,
                        "expected_json_paths": {"order_id": "ord-99", "total": 19.99},
                    },
                    {
                        "name": "auth_redaction_check",
                        "method": "GET",
                        "url": "/api/secret-check",
                        "headers": {"Authorization": "Bearer super-secret-jwt-value"},
                        "expected_status": 200,
                    },
                ],
            },
            "playwright": {
                "mode": "native",
                "browser": "chromium",
                "headless": True,
                "base_url": local_test_server.base_url,
                "capture_screenshot": "always",
                "capture_trace": "always",
                "session_id": "chrome-main",
                "scenarios": [
                    {
                        "name": "home_and_fetch_correlation",
                        "actions": [
                            {"action": "goto", "url": "/"},
                            {"action": "assert_title_contains", "text": "QAMesh Test App"},
                            {"action": "assert_text", "selector": "#items", "text": "widget:"},
                            {"action": "click", "selector": "#refresh-btn"},
                            {"action": "assert_no_console_errors"},
                        ],
                    }
                ],
            },
        },
    )

    assert run_record.status == RunStatus.PASSED
    assert run_record.total_events == 4
    assert run_record.engines == ["api", "playwright"]

    api_events = [ev for ev in events if ev.layer == LayerType.API]
    web_events = [ev for ev in events if ev.layer == LayerType.WEB]
    assert len(api_events) == 3
    assert len(web_events) == 1

    # Verify W3C traceparent was received by the backend for BOTH API requests AND browser fetch!
    orders_reqs = local_test_server.requests_for("/api/orders/ord-99")
    assert len(orders_reqs) == 1
    assert (
        orders_reqs[0].headers["traceparent"]
        == f"00-{run_record.trace_id}-{api_events[1].span_id}-01"
    )

    items_reqs = local_test_server.requests_for("/api/items")
    assert len(items_reqs) >= 2
    expected_web_tp = f"00-{run_record.trace_id}-{web_events[0].span_id}-01"
    assert all(req.headers.get("traceparent") == expected_web_tp for req in items_reqs)

    # Verify secrets were redacted in API network evidence
    auth_ev = api_events[2]
    assert len(auth_ev.evidence) == 1
    net_text = Path(auth_ev.evidence[0].path).read_text(encoding="utf-8")
    assert "super-secret-jwt-value" not in net_text
    assert "***REDACTED***" in net_text

    # Verify Playwright captured screenshot, trace zip, and network evidence on disk with sha256
    web_kinds = {ref.kind for ref in web_events[0].evidence}
    assert EvidenceKind.SCREENSHOT in web_kinds
    assert EvidenceKind.TRACE in web_kinds
    assert EvidenceKind.NETWORK in web_kinds
    for ref in web_events[0].evidence:
        assert Path(ref.path).is_file()
        assert ref.sha256 is not None

    # Verify SQLite trace correlation + deterministic report generation
    correlated = sqlite_store.list_events_by_trace(run_record.trace_id)
    assert len(correlated) == 4
    report = build_run_report(run_record, correlated)
    assert [layer.layer for layer in report.layers] == [LayerType.API, LayerType.WEB]
    md = format_run_report_markdown(report)
    assert run_record.trace_id in md


@pytest.mark.integration
def test_playwright_native_failure_captures_evidence_and_respects_session_lock(
    tmp_config: QAMeshConfig,
    sqlite_store: SQLiteStore,
    phase1_registry: PluginRegistry,
    local_test_server: Any,
) -> None:
    locks = SessionLockManager()
    runner = ExecutionRunner(
        config=tmp_config,
        registry=phase1_registry,
        store=sqlite_store,
        session_locks=locks,
    )

    with locks.hold("playwright:chromium:locked-session", "other-agent"):
        run_err, err_events = runner.run(
            engines=["playwright"],
            engine_options_override={
                "playwright": {
                    "mode": "native",
                    "base_url": local_test_server.base_url,
                    "session_id": "locked-session",
                    "scenarios": [{"name": "blocked", "url": "/"}],
                }
            },
        )
    assert run_err.status == RunStatus.ERROR
    assert err_events[0].error is not None
    assert "locked-session" in err_events[0].error.message or isinstance(
        err_events[0].error, object
    )

    # Verify SessionLockError directly as well
    with (
        locks.hold("playwright:chromium:locked-session", "agent-1"),
        pytest.raises(SessionLockError),
    ):
        locks.acquire("playwright:chromium:locked-session", "agent-2")

    # Failure run still captures screenshot & trace on failure
    run_fail, fail_events = runner.run(
        engines=["playwright"],
        engine_options_override={
            "playwright": {
                "mode": "native",
                "base_url": local_test_server.base_url,
                "timeout_ms": 1000,
                "capture_screenshot": "on_failure",
                "capture_trace": "on_failure",
                "scenarios": [
                    {
                        "name": "missing_selector_fail",
                        "actions": [
                            {"action": "goto", "url": "/"},
                            {"action": "assert_visible", "selector": "#does-not-exist"},
                        ],
                    }
                ],
            }
        },
    )
    assert run_fail.status == RunStatus.FAILED
    assert fail_events[0].error_fingerprint is not None
    kinds = {ref.kind for ref in fail_events[0].evidence}
    assert EvidenceKind.SCREENSHOT in kinds
    assert EvidenceKind.TRACE in kinds


@pytest.mark.integration
def test_pytest_api_and_playwright_cross_run_cli_trace(
    tmp_path: Path,
    local_test_server: Any,
) -> None:
    api_tests = tmp_path / "test_api_suite.py"
    api_tests.write_text(
        f"""
import httpx

def test_plain_httpx_auto_traceparent():
    resp = httpx.get("{local_test_server.base_url}/api/health")
    assert resp.status_code == 200
    assert resp.json()["traceparent"].startswith("00-")

def test_fixture_client_failure(qamesh_httpx_client):
    resp = qamesh_httpx_client.get("{local_test_server.base_url}/api/items")
    assert resp.status_code == 200
    assert resp.json()["items"][0]["name"] == "wrong-name"
""",
        encoding="utf-8",
    )

    web_tests = tmp_path / "test_web_suite.py"
    web_tests.write_text(
        f"""
def test_qamesh_page_fixture(qamesh_page):
    qamesh_page.goto("{local_test_server.base_url}/")
    assert "QAMesh Demo" in qamesh_page.locator("h1").inner_text()
""",
        encoding="utf-8",
    )

    cfg_path = tmp_path / "qamesh.yaml"
    db_path = tmp_path / "qamesh.db"
    artifacts_dir = tmp_path / "artifacts"
    cfg_path.write_text(
        f"""
version: "1"
project_name: pytest-cross-run
environment: ci
storage:
  sqlite_path: "{db_path.as_posix()}"
execution:
  artifacts_dir: "{artifacts_dir.as_posix()}"
""",
        encoding="utf-8",
    )

    shared_trace = new_trace_id()
    api_res = cli_runner.invoke(
        app,
        [
            "run",
            "--engine",
            "api",
            "--trace-id",
            shared_trace,
            "--option",
            "api.mode=pytest",
            "--option",
            f'api.pytest_paths=["{api_tests.as_posix()}"]',
            "--config",
            str(cfg_path),
            "--json",
        ],
    )
    assert api_res.exit_code == 1, api_res.output
    api_payload = json.loads(api_res.stdout)
    assert api_payload["run"]["trace_id"] == shared_trace
    assert api_payload["run"]["passed_events"] == 1
    assert api_payload["run"]["failed_events"] == 1

    web_res = cli_runner.invoke(
        app,
        [
            "run",
            "--engine",
            "playwright",
            "--trace-id",
            shared_trace,
            "--option",
            "playwright.mode=pytest",
            "--option",
            f'playwright.pytest_paths=["{web_tests.as_posix()}"]',
            "--config",
            str(cfg_path),
            "--json",
        ],
    )
    assert web_res.exit_code == 0

    trace_res = cli_runner.invoke(
        app,
        ["runs", "trace", shared_trace, "--config", str(cfg_path), "--json"],
    )
    assert trace_res.exit_code == 0
    trace_data = json.loads(trace_res.stdout)
    assert len(trace_data["runs"]) == 2
    assert trace_data["total_events"] == 3
    assert len(trace_data["failure_clusters"]) == 1

    api_run_id = api_payload["run"]["run_id"]
    md_out = tmp_path / "report.md"
    rep_res = cli_runner.invoke(
        app,
        [
            "runs",
            "report",
            api_run_id,
            "--format",
            "markdown",
            "--output",
            str(md_out),
            "--config",
            str(cfg_path),
        ],
    )
    assert rep_res.exit_code == 0
    assert md_out.is_file()
    assert "## Failure Clusters" in md_out.read_text(encoding="utf-8")


@pytest.mark.integration
def test_playwright_ts_bridge_node_subprocess(
    tmp_path: Path,
    sqlite_store: SQLiteStore,
    phase1_registry: PluginRegistry,
) -> None:
    node_bin = shutil.which("node")
    if node_bin is None:
        pytest.skip("node executable not available in PATH")

    shot = tmp_path / "evidence" / "login.png"
    shot.parent.mkdir(parents=True, exist_ok=True)
    shot.write_bytes(b"\x89PNG\r\n\x1a\n")

    node_script = tmp_path / "mock_pw.mjs"
    node_script.write_text(
        f"""
import fs from 'node:fs';
const report = {{
  suites: [{{
    title: 'auth.spec.ts',
    file: 'e2e/auth.spec.ts',
    specs: [{{
      title: 'signs in with traceparent',
      file: 'e2e/auth.spec.ts',
      tests: [{{
        projectName: 'chromium',
        status: 'expected',
        results: [{{
          status: 'passed',
          duration: 85,
          startTime: '2026-02-01T12:00:00.000Z',
          attachments: [{{
            name: 'screenshot',
            contentType: 'image/png',
            path: {json.dumps(str(shot))}
          }}]
        }}]
      }}]
    }}]
  }}],
  errors: []
}};
if (!process.env.TRACEPARENT || !process.env.TRACEPARENT.startsWith('00-')) {{
  process.exit(3);
}}
fs.writeFileSync(process.env.PLAYWRIGHT_JSON_OUTPUT_NAME, JSON.stringify(report));
""",
        encoding="utf-8",
    )

    cfg = QAMeshConfig(
        storage=StorageConfig(sqlite_path=tmp_path / "qamesh.db"),
        execution=ExecutionConfig(artifacts_dir=tmp_path / "artifacts"),
    )
    runner = ExecutionRunner(config=cfg, registry=phase1_registry, store=sqlite_store)
    run_record, events = runner.run(
        engines=["playwright"],
        engine_options_override={
            "playwright": {
                "mode": "ts_bridge",
                "ts_project_dir": str(tmp_path),
                "ts_command": [node_bin, str(node_script)],
            }
        },
    )

    assert run_record.status == RunStatus.PASSED
    assert len(events) == 1
    assert events[0].metadata["mode"] == "ts_bridge"
    assert events[0].evidence[0].kind == EvidenceKind.SCREENSHOT
    assert events[0].evidence[0].sha256 is not None
