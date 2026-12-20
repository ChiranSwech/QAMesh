"""End-to-end tests for CLI standalone HTML output and file:// browser rendering."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from qamesh.cli.app import app
from qamesh.core.config import ExecutionConfig, QAMeshConfig, StorageConfig
from qamesh.core.events import (
    EventSchemaV1,
    EventStatus,
    EvidenceKind,
    EvidenceRef,
    ExecutionError,
    LayerType,
    RunRecord,
    RunStatus,
    new_trace_id,
)
from qamesh.core.reporting import build_standalone_html_from_store
from qamesh.core.storage import SQLiteStore

cli_runner = CliRunner()
_PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


@pytest.mark.integration
def test_cli_standalone_html_generation_and_file_uri_rendering(
    tmp_path: Path,
    local_test_server: Any,
) -> None:
    from playwright.sync_api import sync_playwright

    # Seed rich multi-layer telemetry across 2 runs into SQLite
    db_path = tmp_path / "qamesh.db"
    artifacts = tmp_path / "artifacts"
    cfg_path = tmp_path / "qamesh.yaml"
    cfg_path.write_text(
        f"""
version: "1"
project_name: standalone-html-e2e
environment: ci
storage:
  sqlite_path: "{db_path.as_posix()}"
execution:
  artifacts_dir: "{artifacts.as_posix()}"
engines:
  api:
    enabled: true
    options:
      mode: httpx
      base_url: "{local_test_server.base_url}"
      default_headers:
        Authorization: "Bearer e2e-hidden-html-token"
      requests:
        - name: health_check
          method: GET
          url: "/api/health"
          expected_status: 200
""",
        encoding="utf-8",
    )

    run_html_path = tmp_path / "cli-run-report.html"
    run_res = cli_runner.invoke(
        app,
        [
            "run",
            "--engine",
            "api",
            "--report-format",
            "html",
            "--report-out",
            str(run_html_path),
            "--config",
            str(cfg_path),
            "--json",
        ],
    )
    assert run_res.exit_code == 0, run_res.output
    run_id = json.loads(run_res.stdout)["run"]["run_id"]
    assert run_html_path.is_file()
    run_html_text = run_html_path.read_text(encoding="utf-8")
    assert "e2e-hidden-html-token" not in run_html_text
    assert "***REDACTED***" in run_html_text

    # Add a rich second run covering screenshot, a11y, k6, evals, and explore healing
    shot_file = artifacts / "shot.png"
    shot_file.parent.mkdir(parents=True, exist_ok=True)
    shot_file.write_bytes(_PNG_1X1)
    a11y_file = artifacts / "a11y.json"
    a11y_file.write_text(
        json.dumps(
            {
                "scanner": "qamesh-builtin-wcag",
                "violations": [
                    {
                        "id": "image-alt",
                        "impact": "critical",
                        "help": "Images must have alt text",
                        "nodes": [{"target": ["img#hero"]}],
                    }
                ],
                "geometry": {"issues": [{"check": "overlap", "element": "button#pay"}]},
            }
        ),
        encoding="utf-8",
    )
    eval_file = artifacts / "eval.json"
    eval_file.write_text(
        json.dumps(
            {
                "framework": "ragas",
                "case_name": "grounded_faq",
                "overall_score": 0.92,
                "passed": True,
                "metrics": [
                    {"metric_name": "faithfulness", "score": 0.92, "passed": True},
                ],
                "prompt": "What is warranty?",
                "actual_output": "3-year warranty",
                "expected_output": "3-year warranty",
            }
        ),
        encoding="utf-8",
    )

    store = SQLiteStore(db_path)
    store.initialize()
    try:
        t2 = new_trace_id()
        r2 = RunRecord(
            run_id="run_rich_2",
            project_name="standalone-html-e2e",
            environment="ci",
            engines=["playwright", "accessibility", "k6", "evals", "explore"],
            status=RunStatus.FAILED,
            trace_id=t2,
            total_events=5,
            passed_events=3,
            failed_events=2,
        )
        store.create_run(r2)
        store.save_events(
            [
                EventSchemaV1(
                    run_id=r2.run_id,
                    trace_id=t2,
                    engine_name="playwright",
                    layer=LayerType.WEB,
                    suite_name="storefront",
                    test_case="checkout_ui",
                    status=EventStatus.PASSED,
                    duration_ms=210.0,
                    tags=["smoke", "web"],
                    device_info={
                        "profile_name": "desktop_1280",
                        "platform": "web",
                        "viewport_width": 1280,
                        "viewport_height": 720,
                    },
                    evidence=[
                        EvidenceRef(
                            kind=EvidenceKind.SCREENSHOT,
                            path=str(shot_file),
                            media_type="image/png",
                        )
                    ],
                ),
                EventSchemaV1(
                    run_id=r2.run_id,
                    trace_id=t2,
                    engine_name="accessibility",
                    layer=LayerType.ACCESSIBILITY,
                    suite_name="a11y",
                    test_case="home_a11y",
                    status=EventStatus.FAILED,
                    duration_ms=145.0,
                    device_info={
                        "profile_name": "mobile_390",
                        "platform": "mobile_web",
                        "viewport_width": 390,
                        "viewport_height": 844,
                        "is_mobile": True,
                    },
                    error=ExecutionError(
                        error_type="AccessibilityViolation",
                        message="Alt missing",
                    ),
                    error_fingerprint="a11yfp01",
                    evidence=[
                        EvidenceRef(
                            kind=EvidenceKind.ACCESSIBILITY_TREE,
                            path=str(a11y_file),
                            media_type="application/json",
                        )
                    ],
                ),
                EventSchemaV1(
                    run_id=r2.run_id,
                    trace_id=t2,
                    engine_name="k6",
                    layer=LayerType.PERFORMANCE,
                    suite_name="perf",
                    test_case="load_smoke",
                    status=EventStatus.PASSED,
                    duration_ms=1200.0,
                    metrics={
                        "http_req_duration_avg": 12.4,
                        "http_req_duration_p90": 22.0,
                        "http_req_duration_p95": 28.5,
                        "http_reqs_rate": 180.0,
                        "http_req_failed_rate": 0.0,
                        "checks_rate": 1.0,
                    },
                ),
                EventSchemaV1(
                    run_id=r2.run_id,
                    trace_id=t2,
                    engine_name="evals",
                    layer=LayerType.AI_EVAL,
                    suite_name="llm",
                    test_case="grounded_faq",
                    status=EventStatus.PASSED,
                    duration_ms=42.0,
                    metrics={"eval_score": 0.92},
                    evidence=[
                        EvidenceRef(
                            kind=EvidenceKind.REPORT,
                            path=str(eval_file),
                            media_type="application/json",
                        )
                    ],
                ),
                EventSchemaV1(
                    run_id=r2.run_id,
                    trace_id=t2,
                    engine_name="explore",
                    layer=LayerType.EXPLORATORY,
                    suite_name="replay",
                    test_case="replay_checkout",
                    status=EventStatus.FAILED,
                    duration_ms=320.0,
                    error=ExecutionError(error_type="SelectorMissing", message="#old-btn gone"),
                    error_fingerprint="heal01",
                    metadata={
                        "healing_proposals": [
                            {
                                "target_test": "replay_checkout",
                                "original_selector": "#old-btn",
                                "proposed_selector": "#new-btn",
                                "confidence": 0.94,
                                "status": "pending_approval",
                                "rationale": "Button text and data-testid matched",
                            }
                        ]
                    },
                ),
            ]
        )
    finally:
        store.close()

    # Export single-file via CLI (`qamesh report export --single-file`)
    single_html = tmp_path / "standalone.html"
    exp_res = cli_runner.invoke(
        app,
        [
            "report",
            "export",
            "--config",
            str(cfg_path),
            "--single-file",
            "--out",
            str(single_html),
            "--json",
        ],
    )
    assert exp_res.exit_code == 0, exp_res.output
    exp_summary = json.loads(exp_res.stdout)
    assert exp_summary["single_file"] is True
    assert exp_summary["runs_exported"] == 2
    assert single_html.is_file()

    # Also test `qamesh runs report <run_id> --format html`
    runs_rep_html = tmp_path / "single-run.html"
    rr_res = cli_runner.invoke(
        app,
        [
            "runs",
            "report",
            run_id,
            "--format",
            "html",
            "--output",
            str(runs_rep_html),
            "--config",
            str(cfg_path),
        ],
    )
    assert rr_res.exit_code == 0, rr_res.output
    assert runs_rep_html.is_file()

    # Load `single_html` strictly over `file://` in headless Chromium and test every tab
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

        page.goto(single_html.resolve().as_uri(), wait_until="load")
        page.locator("text=standalone-html-e2e Quality Report").wait_for(state="visible")
        assert page.locator("svg.q-svg").count() >= 2

        # Theme toggle Dark -> Light
        page.locator("#btn-theme").click()
        assert page.evaluate("document.documentElement.getAttribute('data-theme')") == "light"

        # Explorer tab + inline base64 screenshot + lightbox modal
        page.locator("button[data-tab='explorer']").click()
        page.locator("button[data-select-event]:has-text('checkout_ui')").click()
        thumb_img = page.locator(".shot-thumb img")
        thumb_img.wait_for(state="visible")
        page.wait_for_function(
            "() => { const el = document.querySelector('.shot-thumb img'); "
            "return Boolean(el && el.complete && el.naturalWidth > 0); }",
            timeout=5000,
        )
        thumb_img.click()
        page.locator("#lightbox-modal.open").wait_for(state="visible")
        page.locator("#lb-close").click()

        # Trace & Timeline tab
        page.locator("button[data-tab='timeline']").click()
        page.locator("text=W3C Cross-Layer Trace Correlation Swimlane").wait_for(state="visible")

        # Domain Insights tab (Device matrix, A11y, Performance, Evals, Exploration Healing)
        page.locator("button[data-tab='domains']").click()
        page.locator("text=Cross-Device & Viewport Matrix").wait_for(state="visible")
        page.locator("text=img#hero").wait_for(state="visible")
        page.locator("text=Performance Load Profiles").wait_for(state="visible")
        page.locator("text=AI / LLM Evaluation Scorecards").wait_for(state="visible")
        page.locator("text=#new-btn").wait_for(state="visible")

        # Run Comparison tab
        page.locator("button[data-tab='diff']").click()
        page.locator("text=Compare Baseline (Run A) vs Target (Run B)").wait_for(state="visible")
        browser.close()

    assert console_errors == []
    assert page_errors == []

    # Also ensure build_standalone_html_from_store handles zero-run empty DB gracefully
    empty_store = SQLiteStore(tmp_path / "empty.db")
    empty_store.initialize()
    try:
        empty_cfg = QAMeshConfig(
            storage=StorageConfig(sqlite_path=tmp_path / "empty.db"),
            execution=ExecutionConfig(artifacts_dir=tmp_path / "empty-art"),
        )
        empty_html = build_standalone_html_from_store(
            empty_store,
            project_name=empty_cfg.project_name,
        )
        assert "<!doctype html>" in empty_html.lower()
    finally:
        empty_store.close()
