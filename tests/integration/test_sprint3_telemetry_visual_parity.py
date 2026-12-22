"""Sprint 3 tests: W3C tracestate/origin scoping, flakiness parity, visual diff, doctor."""

from __future__ import annotations

import json
import struct
import threading
import zlib
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from qamesh.cli.app import app
from qamesh.core.config import ExecutionConfig, QAMeshConfig, StorageConfig
from qamesh.core.contracts import EngineContext, ExecutionRequest
from qamesh.core.events import (
    EventSchemaV1,
    EventStatus,
    LayerType,
    RunProvenance,
    RunRecord,
    RunStatus,
    extract_traceparent,
    format_tracestate,
    new_trace_id,
    should_propagate_trace,
)
from qamesh.core.execution import ExecutionRunner
from qamesh.core.plugins import PluginRegistry
from qamesh.core.reporting import (
    analyze_flakiness,
    build_run_report,
    build_standalone_html_from_store,
    compute_flakiness_from_events,
    format_run_report_html,
)
from qamesh.core.storage import SQLiteStore
from qamesh.dashboard import create_dashboard_server
from qamesh.engines.accessibility import AccessibilityEnginePlugin
from qamesh.engines.explore import ExplorationEnginePlugin
from qamesh.engines.explore.visual_qa import (
    compare_png_screenshots,
    decode_png_rgba,
    encode_rgba_png,
    read_png_dimensions,
)
from qamesh.engines.mobilewright import MobilewrightEnginePlugin
from qamesh.engines.playwright import PlaywrightEnginePlugin
from qamesh.mcp.service import QAMeshMCPService

cli_runner = CliRunner()


def _encode_png_with_filter(width: int, height: int, rgba: bytes, *, filter_type: int) -> bytes:
    """Encode an RGBA PNG forcing a specific PNG scanline filter type (0=None, 1=Sub, 2=Up)."""
    stride = width * 4
    raw = bytearray((stride + 1) * height)
    prev = bytearray(stride)
    for y in range(height):
        row_in = rgba[y * stride : (y + 1) * stride]
        out_off = y * (stride + 1)
        raw[out_off] = filter_type
        for i in range(stride):
            x = row_in[i]
            if filter_type == 0:
                raw[out_off + 1 + i] = x
            elif filter_type == 1:
                a = row_in[i - 4] if i >= 4 else 0
                raw[out_off + 1 + i] = (x - a) & 0xFF
            elif filter_type == 2:
                b = prev[i]
                raw[out_off + 1 + i] = (x - b) & 0xFF
        prev = bytearray(row_in)

    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack("!I", len(data)) + ctype + data + struct.pack("!I", crc)

    ihdr = struct.pack("!IIBBBBB", width, height, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(raw), level=6)
    return (
        b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")
    )


_PNG_1X1_BYTES = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00"
    b"\x1f\x15c4\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


@pytest.fixture()
def dual_origin_servers() -> Iterator[tuple[str, str, list[dict[str, str]], list[dict[str, str]]]]:
    primary_headers: list[dict[str, str]] = []
    third_party_headers: list[dict[str, str]] = []

    class _ThirdHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return None

        def do_GET(self) -> None:
            hdrs = {k.lower(): v for k, v in self.headers.items()}
            third_party_headers.append(hdrs)
            if self.path == "/pixel.png":
                body = _PNG_1X1_BYTES
                ct = "image/png"
            else:
                body = b'{"third_party":"ok"}'
                ct = "application/json"
            self.send_response(200)
            self.send_header("Content-Type", ct)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    third_srv = ThreadingHTTPServer(("127.0.0.1", 0), _ThirdHandler)
    third_url = f"http://127.0.0.1:{third_srv.server_address[1]}"

    class _PrimaryHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return None

        def do_GET(self) -> None:
            hdrs = {k.lower(): v for k, v in self.headers.items()}
            primary_headers.append(hdrs)
            if self.path == "/api/ping":
                body = b'{"ok":true}'
                ct = "application/json"
            elif self.path == "/api/pixel.png":
                body = _PNG_1X1_BYTES
                ct = "image/png"
            else:
                body = f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8" /><title>Origin Trace Check</title></head>
<body style="background:#fff;color:#111;margin:16px;">
  <h1>Primary App</h1>
  <img src="/api/pixel.png" alt="local" width="1" height="1" />
  <img src="{third_url}/pixel.png" alt="third" width="1" height="1" />
  <button id="go-btn" type="button" style="min-width:60px;min-height:44px;">Ping</button>
  <script>
    fetch('/api/ping').catch(() => {{}});
  </script>
</body>
</html>""".encode()
                ct = "text/html; charset=utf-8"

            self.send_response(200)
            self.send_header("Content-Type", ct)
            if tp := hdrs.get("traceparent"):
                # Deliberately emit mixed-case response header to test case-insensitive extraction.
                self.send_header("TraceParent", tp)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    primary_srv = ThreadingHTTPServer(("127.0.0.1", 0), _PrimaryHandler)
    primary_url = f"http://127.0.0.1:{primary_srv.server_address[1]}"

    t1 = threading.Thread(target=primary_srv.serve_forever, daemon=True)
    t2 = threading.Thread(target=third_srv.serve_forever, daemon=True)
    t1.start()
    t2.start()
    try:
        yield primary_url, third_url, primary_headers, third_party_headers
    finally:
        primary_srv.shutdown()
        primary_srv.server_close()
        third_srv.shutdown()
        third_srv.server_close()


def test_w3c_tracestate_helper_and_origin_scoping_unit() -> None:
    assert format_tracestate("run_abc123") == "qamesh=run:run_abc123"
    assert format_tracestate("run,a=b") == "qamesh=run:run_a_b"
    assert not format_tracestate("run_1").startswith("tracestate=")

    parsed = extract_traceparent(
        {
            "TraceParent": "00-11111111222222223333333344444444-5555555566666666-01",
            "TraceState": "qamesh=run:run_abc123",
        }
    )
    assert parsed is not None
    assert parsed.trace_id == "11111111222222223333333344444444"
    assert parsed.tracestate == "qamesh=run:run_abc123"

    allowed = {"http://127.0.0.1:8080"}
    assert should_propagate_trace("http://127.0.0.1:8080/api", allowed, False) is True
    assert should_propagate_trace("https://analytics.example.com/collect", allowed, False) is False
    assert should_propagate_trace("https://analytics.example.com/collect", allowed, True) is True


@pytest.mark.integration
def test_cross_engine_tracestate_and_third_party_origin_isolation(
    tmp_path: Path,
    dual_origin_servers: tuple[str, str, list[dict[str, str]], list[dict[str, str]]],
) -> None:
    primary_url, _, primary_headers, third_party_headers = dual_origin_servers
    cfg = QAMeshConfig(
        project_name="trace-isolation",
        environment="test",
        storage=StorageConfig(sqlite_path=tmp_path / "trace.db"),
        execution=ExecutionConfig(artifacts_dir=tmp_path / "artifacts"),
    )
    registry = PluginRegistry()
    registry.register_plugin(PlaywrightEnginePlugin(), name="playwright")
    registry.register_plugin(AccessibilityEnginePlugin(), name="accessibility")
    registry.register_plugin(ExplorationEnginePlugin(), name="explore")
    registry.register_plugin(MobilewrightEnginePlugin(), name="mobile")
    store = SQLiteStore(cfg.storage.sqlite_path)
    runner = ExecutionRunner(config=cfg, registry=registry, store=store)
    trace_id = "1234567890abcdef1234567890abcdef"

    try:
        # 1. Playwright: mixed-case TraceParent response parsing & zero leak to third_party_srv
        pw_run, pw_events = runner.run(
            engines=["playwright"],
            trace_id=trace_id,
            engine_options_override={
                "playwright": {
                    "mode": "native",
                    "base_url": primary_url,
                    "scenarios": [
                        {
                            "name": "origin_check",
                            "actions": [{"action": "goto", "url": "/"}],
                        }
                    ],
                }
            },
        )
        assert pw_run.status == RunStatus.PASSED
        assert pw_events[0].metadata.get("correlated_traceparents")
        assert any(h.get("tracestate") == f"qamesh=run:{pw_run.run_id}" for h in primary_headers)
        assert len(third_party_headers) >= 1
        assert all("traceparent" not in h and "tracestate" not in h for h in third_party_headers)

        # 2. Accessibility: origin-scoped propagation & compliant tracestate
        primary_headers.clear()
        third_party_headers.clear()
        a11y_run, a11y_events = runner.run(
            engines=["accessibility"],
            trace_id=trace_id,
            engine_options_override={
                "accessibility": {
                    "mode": "playwright_axe",
                    "base_url": primary_url,
                    "targets": [{"name": "home", "url": "/"}],
                }
            },
        )
        assert a11y_events
        assert any(h.get("tracestate") == f"qamesh=run:{a11y_run.run_id}" for h in primary_headers)
        assert len(third_party_headers) >= 1
        assert all("traceparent" not in h and "tracestate" not in h for h in third_party_headers)

        # 3. Explore: origin-scoped route propagation & compliant tracestate
        primary_headers.clear()
        third_party_headers.clear()
        exp_run, exp_events = runner.run(
            engines=["explore"],
            trace_id=trace_id,
            engine_options_override={
                "explore": {
                    "mode": "web_explore",
                    "base_url": primary_url,
                    "start_urls": ["/"],
                    "personas": [{"name": "explorer_p", "max_steps": 1}],
                }
            },
        )
        assert exp_run.status == RunStatus.PASSED and exp_events
        assert any(h.get("tracestate") == f"qamesh=run:{exp_run.run_id}" for h in primary_headers)
        assert len(third_party_headers) >= 1
        assert all("traceparent" not in h and "tracestate" not in h for h in third_party_headers)
    finally:
        store.close()


@pytest.mark.integration
def test_flakiness_parity_across_core_dashboard_api_and_standalone_html(tmp_path: Path) -> None:
    cfg = QAMeshConfig(
        project_name="flake-parity",
        environment="ci",
        storage=StorageConfig(sqlite_path=tmp_path / "flake.db"),
        execution=ExecutionConfig(artifacts_dir=tmp_path / "artifacts"),
    )
    store = SQLiteStore(cfg.storage.sqlite_path)
    store.initialize()
    base_time = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)

    # 4 chronological runs testing:
    # - test_case='shared_login' across two DIFFERENT layers (web flaky, accessibility error)
    # - skipped step inside a stable sequence (must remain stable, SKIPPED ignored in transitions)
    # - FAILED followed by ERROR followed by FAILED (consistently_failing with 0 flips)
    specs = [
        ("r1", EventStatus.PASSED, EventStatus.PASSED, EventStatus.FAILED, EventStatus.PASSED),
        ("r2", EventStatus.FAILED, EventStatus.SKIPPED, EventStatus.ERROR, EventStatus.PASSED),
        ("r3", EventStatus.PASSED, EventStatus.PASSED, EventStatus.FAILED, EventStatus.PASSED),
        ("r4", EventStatus.ERROR, EventStatus.PASSED, EventStatus.ERROR, EventStatus.ERROR),
    ]
    try:
        for idx, (rid, s_web_flake, s_skip_stable, s_cons_fail, s_a11y_shared) in enumerate(specs):
            started = base_time + timedelta(minutes=idx)
            run = RunRecord(
                run_id=rid,
                project_name=cfg.project_name,
                environment=cfg.environment,
                engines=["playwright", "accessibility"],
                status=RunStatus.FAILED,
                trace_id=new_trace_id(),
                started_at=started,
                ended_at=started + timedelta(seconds=5),
                total_events=4,
                provenance=RunProvenance(ci_provider="test", commit_sha="same-revision"),
            )
            store.create_run(run)
            store.save_events(
                [
                    EventSchemaV1(
                        run_id=rid,
                        trace_id=run.trace_id,
                        engine_name="playwright",
                        layer=LayerType.WEB,
                        suite_name="auth",
                        test_case="shared_login",
                        status=s_web_flake,
                        started_at=started,
                        ended_at=started + timedelta(seconds=1),
                    ),
                    EventSchemaV1(
                        run_id=rid,
                        trace_id=run.trace_id,
                        engine_name="accessibility",
                        layer=LayerType.ACCESSIBILITY,
                        suite_name="auth",
                        test_case="shared_login",
                        status=s_a11y_shared,
                        started_at=started,
                        ended_at=started + timedelta(seconds=1),
                    ),
                    EventSchemaV1(
                        run_id=rid,
                        trace_id=run.trace_id,
                        engine_name="playwright",
                        layer=LayerType.WEB,
                        suite_name="nav",
                        test_case="skip_preserves_stability",
                        status=s_skip_stable,
                        started_at=started,
                        ended_at=started + timedelta(seconds=1),
                    ),
                    EventSchemaV1(
                        run_id=rid,
                        trace_id=run.trace_id,
                        engine_name="playwright",
                        layer=LayerType.WEB,
                        suite_name="checkout",
                        test_case="failed_and_errored",
                        status=s_cons_fail,
                        started_at=started,
                        ended_at=started + timedelta(seconds=1),
                    ),
                ]
            )

        core_flake = analyze_flakiness(store, limit=30)
        assert core_flake.total_unique_tests == 4
        assert core_flake.flaky_tests == 0
        assert core_flake.inconsistent_same_revision_tests == 2
        assert core_flake.consistently_failing_tests == 1  # FAILED/ERROR mix
        assert core_flake.stable_tests == 1  # SKIPPED doesn't cause transition!

        by_key = {ins.test_key: ins for ins in core_flake.insights}
        assert "playwright::web::auth::shared_login" in by_key
        assert "accessibility::accessibility::auth::shared_login" in by_key
        assert by_key["playwright::web::nav::skip_preserves_stability"].classification == "stable"
        assert (
            by_key["playwright::web::auth::shared_login"].classification
            == "inconsistent_same_revision"
        )
        assert (
            by_key["playwright::web::checkout::failed_and_errored"].classification
            == "consistently_failing"
        )

        # Parity with Dashboard /api/flakiness
        registry = PluginRegistry()
        srv = create_dashboard_server(
            cfg,
            host="127.0.0.1",
            port=0,
            root_dir=tmp_path,
            registry=registry,
        )
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            api_flake = httpx.get(f"{srv.url}/api/flakiness?limit=30", timeout=5.0).json()
        finally:
            srv.shutdown()

        # Parity with build_standalone_html_from_store
        html = build_standalone_html_from_store(store, limit=30, run_id="r2")
        start_marker = '<script id="qamesh-report-payload" type="application/json">'
        payload_start = html.index(start_marker) + len(start_marker)
        payload_end = html.index("</script>", payload_start)
        html_payload = json.loads(html[payload_start:payload_end].replace("<\\/", "</"))
        html_flake = html_payload["flakiness"]

        assert html_flake["flaky_tests"] == api_flake["flaky_tests"] == core_flake.flaky_tests
        assert (
            html_flake["consistently_failing_tests"]
            == api_flake["consistently_failing_tests"]
            == core_flake.consistently_failing_tests
        )
        assert html_flake["stable_tests"] == api_flake["stable_tests"] == core_flake.stable_tests
        html_rates = {i["test_key"]: i["flake_rate"] for i in html_flake["insights"]}
        api_rates = {i["test_key"]: i["flake_rate"] for i in api_flake["insights"]}
        core_rates = {i.test_key: i.flake_rate for i in core_flake.insights}
        assert html_rates == api_rates == core_rates

        # Single-run format_run_report_html delegates cleanly to compute_flakiness_from_events
        r1 = store.get_run("r1")
        assert r1 is not None
        r1_evs = store.list_events("r1")
        single_html = format_run_report_html(build_run_report(r1, r1_evs), r1_evs)
        s_start = single_html.index(start_marker) + len(start_marker)
        s_end = single_html.index("</script>", s_start)
        single_flake = json.loads(single_html[s_start:s_end].replace("<\\/", "</"))["flakiness"]
        expected_single = compute_flakiness_from_events(
            r1_evs,
            runs_analyzed=1,
            run_provenance={r1.run_id: r1.provenance},
        ).model_dump(mode="json")
        assert single_flake == expected_single
    finally:
        store.close()


def test_rgba_pixel_diff_filters_tolerance_masks_and_diff_artifact(tmp_path: Path) -> None:
    w, h = 20, 20
    base_rgba = bytearray([40, 120, 200, 255] * (w * h))
    # Vary stripe across image so filter 0, 1, 2 produce very different IDAT bytes
    for y in range(h):
        for x in range(w):
            off = (y * w + x) * 4
            base_rgba[off] = (x * 11 + y * 5) % 256
            base_rgba[off + 1] = (x * 7 + y * 13) % 256

    base_png_f0 = _encode_png_with_filter(w, h, bytes(base_rgba), filter_type=0)
    same_png_f1 = _encode_png_with_filter(w, h, bytes(base_rgba), filter_type=1)
    same_png_f2 = _encode_png_with_filter(w, h, bytes(base_rgba), filter_type=2)
    assert base_png_f0 != same_png_f1 != same_png_f2

    base_path = tmp_path / "baseline.png"
    base_path.write_bytes(base_png_f0)

    # Identical pixels across different PNG filter modes -> 0.0 diff_ratio!
    for alt in (same_png_f1, same_png_f2):
        res = compare_png_screenshots(alt, base_path)
        assert res["identical"] is True
        assert res["diff_ratio"] == 0.0
        assert res["exceeds_threshold"] is False

    # Small delta within pixel_threshold=8 -> ignored
    minor_rgba = bytearray(base_rgba)
    minor_rgba[0] = (minor_rgba[0] + 4) if minor_rgba[0] < 240 else minor_rgba[0] - 4
    res_minor = compare_png_screenshots(
        encode_rgba_png(w, h, minor_rgba),
        base_path,
        pixel_threshold=8,
    )
    assert res_minor["identical"] is True
    assert res_minor["changed_pixels"] == 0

    # Large delta inside masked region -> ignored by ignore_regions!
    masked_rgba = bytearray(base_rgba)
    for y in range(2, 8):
        for x in range(2, 8):
            off = (y * w + x) * 4
            masked_rgba[off] = 255
            masked_rgba[off + 1] = 0
            masked_rgba[off + 2] = 0
    res_masked = compare_png_screenshots(
        encode_rgba_png(w, h, masked_rgba),
        base_path,
        ignore_regions=[{"x": 2, "y": 2, "width": 6, "height": 6}],
    )
    assert res_masked["masked_pixels"] == 36
    assert res_masked["changed_pixels"] == 0
    assert res_masked["identical"] is True

    # Unmasked regression -> exceeds_threshold=True + valid diff PNG written
    diff_path = tmp_path / "visual-diff.png"
    res_regressed = compare_png_screenshots(
        encode_rgba_png(w, h, masked_rgba),
        base_path,
        max_diff_ratio=0.02,
        diff_output_path=diff_path,
    )
    assert res_regressed["exceeds_threshold"] is True
    assert res_regressed["changed_pixels"] == 36
    assert res_regressed["diff_ratio"] == round(36 / 400, 6)
    assert diff_path.is_file()
    diff_bytes = diff_path.read_bytes()
    assert read_png_dimensions(diff_bytes) == (w, h)
    decoded_diff = decode_png_rgba(diff_bytes)
    assert decoded_diff is not None


@pytest.mark.integration
def test_explore_visual_regression_with_ignore_selectors_and_fail_gate(tmp_path: Path) -> None:
    variant = {"text": "v1", "bg": "#1d4ed8"}

    class _VisualHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return None

        def do_GET(self) -> None:
            html = f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8" /><title>Visual QA Fixture</title></head>
<body style="margin:0;padding:16px;background:#ffffff;font-family:sans-serif;">
  <div id="dynamic-clock" style="padding:8px;background:#f3f4f6;color:#111827;">
    Clock: {variant["text"]}
  </div>
  <div id="hero-banner"
       style="margin-top:12px;width:240px;height:80px;background:{variant["bg"]};color:#fff;padding:12px;">
    Hero Banner
  </div>
</body>
</html>""".encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _VisualHandler)
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()

    try:
        adapter = ExplorationEnginePlugin().qamesh_register_engines()[0]
        base_ctx = EngineContext(
            run_id="vis_base",
            trace_id=new_trace_id(),
            project_name="vis",
            environment="test",
            artifacts_dir=tmp_path / "base_art",
        )
        adapter.setup(base_ctx)
        res_base = adapter.execute(
            ExecutionRequest(
                run_id="vis_base",
                trace_id=base_ctx.trace_id,
                options={
                    "mode": "web_explore",
                    "base_url": url,
                    "start_urls": ["/"],
                    "run_visual_qa": True,
                    "capture_screenshots": True,
                    "personas": [{"name": "vqa", "max_steps": 1}],
                },
            ),
            base_ctx,
        )
        baseline_shot = next(
            Path(ref.path)
            for ref in res_base.events[0].evidence
            if Path(ref.path).name == "step_00_initial.png"
        )

        # Mutate ONLY #dynamic-clock while masking it via ignore_selectors -> PASSES!
        variant["text"] = "v2-clock-ticked"
        masked_ctx = EngineContext(
            run_id="vis_masked",
            trace_id=new_trace_id(),
            project_name="vis",
            environment="test",
            artifacts_dir=tmp_path / "masked_art",
        )
        res_masked = adapter.execute(
            ExecutionRequest(
                run_id="vis_masked",
                trace_id=masked_ctx.trace_id,
                options={
                    "mode": "web_explore",
                    "base_url": url,
                    "start_urls": ["/"],
                    "baseline_screenshot_path": str(baseline_shot),
                    "ignore_selectors": ["#dynamic-clock"],
                    "visual_max_diff_ratio": 0.005,
                    "fail_on_visual_issues": True,
                    "personas": [{"name": "vqa", "max_steps": 1}],
                },
            ),
            masked_ctx,
        )
        assert res_masked.status == RunStatus.PASSED

        # Mutate unmasked #hero-banner -> FAILS with VisualQAIssueError + visual-diff.png!
        variant["bg"] = "#dc2626"
        fail_ctx = EngineContext(
            run_id="vis_fail",
            trace_id=new_trace_id(),
            project_name="vis",
            environment="test",
            artifacts_dir=tmp_path / "fail_art",
        )
        res_fail = adapter.execute(
            ExecutionRequest(
                run_id="vis_fail",
                trace_id=fail_ctx.trace_id,
                options={
                    "mode": "web_explore",
                    "base_url": url,
                    "start_urls": ["/"],
                    "baseline_screenshot_path": str(baseline_shot),
                    "ignore_selectors": ["#dynamic-clock"],
                    "visual_max_diff_ratio": 0.005,
                    "fail_on_visual_issues": True,
                    "personas": [{"name": "vqa", "max_steps": 1}],
                },
            ),
            fail_ctx,
        )
        assert res_fail.status == RunStatus.FAILED
        assert res_fail.events[0].error is not None
        assert res_fail.events[0].error.error_type == "VisualQAIssueError"
        assert any(
            Path(ref.path).name == "visual-diff.png" and Path(ref.path).is_file()
            for ref in res_fail.events[0].evidence
        )
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.integration
def test_doctor_and_mcp_report_honest_a11y_scanner_and_remediation(tmp_path: Path) -> None:
    cfg_path = tmp_path / "qamesh.yaml"
    cfg_path.write_text(
        f"""
version: "1"
project_name: doc-check
storage:
  sqlite_path: "{(tmp_path / "doc.db").as_posix()}"
execution:
  artifacts_dir: "{(tmp_path / "doc-art").as_posix()}"
""",
        encoding="utf-8",
    )
    doc_res = cli_runner.invoke(app, ["doctor", "--config", str(cfg_path), "--json"])
    assert doc_res.exit_code == 0
    payload = json.loads(doc_res.stdout)
    expected_scanner = (
        "axe-core" if payload["optional_dependencies"]["axe_core"] else "qamesh-builtin-wcag"
    )
    assert payload["accessibility_scanner"] == expected_scanner
    assert isinstance(payload["remediation"], dict)

    svc = QAMeshMCPService(root_dir=tmp_path, config_path=cfg_path)
    mcp_engines = svc.list_engines()
    assert mcp_engines["accessibility_scanner"] == expected_scanner
