"""Integration regression tests for Sprint 5 security, reliability, and intelligence fixes."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from typer.testing import CliRunner

from qamesh.cli.app import app
from qamesh.core.config import ExecutionConfig, PermissionProfile, QAMeshConfig, StorageConfig
from qamesh.core.contracts import EngineContext, ExecutionRequest
from qamesh.core.events import EventStatus, RunRecord, RunStatus
from qamesh.core.execution import ExecutionRunner
from qamesh.core.plugins import PluginRegistry
from qamesh.core.storage import SQLiteStore
from qamesh.dashboard import export_static_bundle
from qamesh.engines.accessibility import AccessibilityEnginePlugin
from qamesh.engines.api import ApiEnginePlugin
from qamesh.engines.dummy import DummyEnginePlugin
from qamesh.engines.explore.explorer import replay_exploration_trace, run_web_persona_exploration
from qamesh.engines.explore.models import PersonaSpec
from qamesh.engines.k6 import K6EnginePlugin
from qamesh.engines.mobilewright import MobileCLIRPCClient, MobilewrightEnginePlugin
from qamesh.engines.mobilewright.ws_rpc import MobileCLITransportError
from qamesh.engines.playwright import PlaywrightEnginePlugin
from qamesh.mcp.server import create_mcp_server

cli_runner = CliRunner()


def _make_cfg(tmp_path: Path) -> tuple[Path, QAMeshConfig]:
    cfg_path = tmp_path / "qamesh.yaml"
    db_path = tmp_path / "data" / "qamesh.db"
    art_dir = tmp_path / "artifacts"
    cfg_path.write_text(
        f"""
version: "1"
project_name: rem-int
environment: test
storage:
  sqlite_path: "{db_path.as_posix()}"
execution:
  artifacts_dir: "{art_dir.as_posix()}"
mcp:
  permission_profile: execute
engines:
  dummy:
    enabled: true
""",
        encoding="utf-8",
    )
    cfg = QAMeshConfig(
        project_name="rem-int",
        environment="test",
        storage=StorageConfig(sqlite_path=db_path),
        execution=ExecutionConfig(artifacts_dir=art_dir),
    )
    return cfg_path, cfg


@pytest.mark.integration
def test_mcp_service_enforces_overrides_url_schemes_and_report_write_guards(
    tmp_path: Path,
) -> None:
    cfg_path, cfg = _make_cfg(tmp_path)
    store = SQLiteStore(cfg.storage.sqlite_path)
    store.initialize()
    try:
        run = RunRecord(
            run_id="r_mcp_rep",
            project_name="rem-int",
            engines=["dummy"],
            status=RunStatus.PASSED,
            total_events=1,
            passed_events=1,
        )
        store.create_run(run)
    finally:
        store.close()

    existing_file = tmp_path / "existing.md"
    existing_file.write_text("# existing user doc", encoding="utf-8")

    server = create_mcp_server(
        config_path=cfg_path,
        root_dir=tmp_path,
        permission_profile=PermissionProfile.EXECUTE,
    )

    async def _run_checks() -> None:
        with pytest.raises(ToolError, match="command/binary"):
            await server.call_tool(
                "run_suite",
                {
                    "engines": ["api"],
                    "options_override": {"api": {"pytest_args": ["-o", "addopts="]}},
                },
            )
        with pytest.raises(ToolError, match="pytest_paths"):
            await server.call_tool(
                "run_api_tests",
                {"pytest_paths": ["../outside_tests"]},
            )
        with pytest.raises(ToolError, match="Unsafe URL scheme"):
            await server.call_tool(
                "run_mobile_suite",
                {"ws_url": "file:///etc/passwd"},
            )
        with pytest.raises(ToolError, match="command/binary"):
            await server.call_tool(
                "run_suite",
                {
                    "engines": ["accessibility"],
                    "options_override": {"accessibility": {"pa11y_command": ["sh"]}},
                },
            )
        with pytest.raises(ToolError, match="Unsafe URL scheme"):
            await server.call_tool(
                "scan_accessibility",
                {"targets": [{"name": "bad", "url": "javascript:alert(1)"}]},
            )
        with pytest.raises(ToolError, match="command/binary"):
            await server.call_tool(
                "run_suite",
                {
                    "engines": ["evals"],
                    "options_override": {"evals": {"promptfoo_command": ["sh"]}},
                },
            )
        with pytest.raises(ToolError, match="Unsafe URL scheme"):
            await server.call_tool(
                "explore_device",
                {"start_urls": ["javascript:alert(1)"]},
            )
        with pytest.raises(ToolError, match="script_path"):
            await server.call_tool(
                "run_k6_profile",
                {"profiles": [{"name": "esc", "script_path": "../outside.js"}]},
            )
        with pytest.raises(ToolError, match="overwrite_workspace_file"):
            await server.call_tool(
                "open_report",
                {"run_id": "r_mcp_rep", "output_path": "existing.md"},
            )
        with pytest.raises(ToolError, match="non_report_file"):
            await server.call_tool(
                "open_report",
                {"run_id": "r_mcp_rep", "output_path": "evil.py"},
            )
        ok = await server.call_tool(
            "open_report",
            {"run_id": "r_mcp_rep", "output_path": "fresh-report.md"},
        )
        assert not ok.is_error
        assert (tmp_path / "fresh-report.md").is_file()

    asyncio.run(_run_checks())


@pytest.mark.integration
def test_sigterm_graceful_interruption_and_cli_runs_show_recovery(tmp_path: Path) -> None:
    cfg_path, cfg = _make_cfg(tmp_path)

    # 1. Child process raises SIGTERM mid-execution -> persists RunStatus.INTERRUPTED cleanly
    sig_script = tmp_path / "sigterm_runner.py"
    sig_script.write_text(
        f"""
import signal, sys, threading, time
from pathlib import Path
from qamesh.core.config import load_config
from qamesh.core.execution import ExecutionRunner
from qamesh.core.plugins import PluginRegistry
from qamesh.core.plugins.hookspecs import hookimpl
from qamesh.core.contracts import EngineMetadata, EngineResult, EngineContext, ExecutionRequest
from qamesh.core.events import LayerType, RunStatus
from qamesh.core.storage import SQLiteStore

class _SlowSigAdapter:
    @property
    def metadata(self):
        return EngineMetadata(
            name="slowsig", version="1.0", layer=LayerType.CORE, description="Slow"
        )
    def validate_config(self, config):
        return None
    def setup(self, context):
        return None
    def execute(self, request, context):
        signal.raise_signal(signal.SIGTERM)
        context.cancel_event.wait(timeout=2.0)
        return EngineResult(engine_name="slowsig", status=RunStatus.PASSED, events=[], exit_code=0)
    def teardown(self, context):
        return None

class _Plug:
    @hookimpl
    def qamesh_register_engines(self):
        return [_SlowSigAdapter()]

cfg = load_config(Path({str(cfg_path)!r}))
reg = PluginRegistry()
reg.register_plugin(_Plug(), name="slowsig")
store = SQLiteStore(cfg.storage.sqlite_path)
try:
    try:
        ExecutionRunner(config=cfg, registry=reg, store=store).run(
            engines=["slowsig"],
            suite_name="sigterm_suite",
        )
    except KeyboardInterrupt:
        pass
finally:
    store.close()
""",
        encoding="utf-8",
    )
    proc = subprocess.run(
        [sys.executable, str(sig_script)],
        capture_output=True,
        text=True,
        timeout=15.0,
    )
    assert proc.returncode == 0, proc.stderr

    store = SQLiteStore(cfg.storage.sqlite_path)
    store.initialize()
    try:
        runs = store.list_runs(limit=5)
        assert len(runs) == 1
        persisted = runs[0]
        assert persisted.status == RunStatus.INTERRUPTED

        # 2. Seed dead-PID running row and verify `qamesh runs show` recovers it automatically
        orphan = RunRecord(
            run_id="r_orphan_show",
            project_name="rem-int",
            engines=["dummy"],
            status=RunStatus.RUNNING,
            metadata={"pid": 999998},
        )
        store.create_run(orphan)
    finally:
        store.close()

    show_res = cli_runner.invoke(
        app,
        ["runs", "show", "r_orphan_show", "--config", str(cfg_path), "--json"],
    )
    assert show_res.exit_code == 0, show_res.output
    show_data = json.loads(show_res.stdout)
    assert show_data["run"]["status"] == "interrupted"


@pytest.mark.integration
def test_k6_pa11y_mobilewright_ws_and_clamped_playwright_timeouts(tmp_path: Path) -> None:
    _, cfg = _make_cfg(tmp_path)
    store = SQLiteStore(cfg.storage.sqlite_path)

    # 1. k6 deadline expires between profile 1 & profile 2 -> emits profile2::timeout ERROR
    reg = PluginRegistry()
    reg.register_plugin(K6EnginePlugin(), name="k6")
    reg.register_plugin(AccessibilityEnginePlugin(), name="accessibility")
    reg.register_plugin(PlaywrightEnginePlugin(), name="playwright")
    reg.register_plugin(MobilewrightEnginePlugin(), name="mobile")

    slow_k6 = tmp_path / "slow_k6.py"
    slow_k6.write_text(
        "from pathlib import Path\n"
        "import json, sys, time\n"
        "mode = Path(sys.argv[1]).read_text(encoding='utf-8').strip()\n"
        "out = sys.argv[2]\n"
        "if mode == 'fast':\n"
        "    payload = {'metrics': {'http_req_duration': {'avg': 5.0}}}\n"
        "    Path(out).write_text(json.dumps(payload), encoding='utf-8')\n"
        "    sys.exit(0)\n"
        "time.sleep(5)\n",
        encoding="utf-8",
    )
    try:
        k6_run, k6_events = ExecutionRunner(config=cfg, registry=reg, store=store).run(
            engines=["k6"],
            timeout_seconds=1.5,
            engine_options_override={
                "k6": {
                    "k6_command": [sys.executable, str(slow_k6), "{script}", "{summary}"],
                    "capture_timeseries": False,
                    "profiles": [
                        {"name": "p1", "inline_script": "fast"},
                        {"name": "p2", "inline_script": "slow"},
                    ],
                }
            },
        )
        assert k6_run.status == RunStatus.ERROR
        assert any(ev.status == EventStatus.PASSED and "p1" in ev.test_case for ev in k6_events)
        assert any(ev.status == EventStatus.ERROR and "p2" in ev.test_case for ev in k6_events)

        # 2. Pa11y malformed JSON emits ERROR (Pa11yParseError), not fake PASSED
        bad_pa11y = tmp_path / "bad_pa11y.py"
        bad_pa11y.write_text("print('{malformed json')", encoding="utf-8")
        p_run, p_events = ExecutionRunner(config=cfg, registry=reg, store=store).run(
            engines=["accessibility"],
            engine_options_override={
                "accessibility": {
                    "mode": "pa11y",
                    "pa11y_command": [sys.executable, str(bad_pa11y), "{url}"],
                    "targets": [{"name": "home", "url": "http://127.0.0.1"}],
                }
            },
        )
        assert p_run.status == RunStatus.ERROR
        assert p_events[0].error is not None
        assert p_events[0].error.error_type == "Pa11yParseError"
    finally:
        store.close()

    # 3. MobileCLIRPCClient rejects spoofed HTTP 101 and cleans _pending on CancelledError
    async def _ws_checks() -> None:
        async def _spoof_handler(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            await reader.readuntil(b"\r\n\r\n")
            writer.write(b"HTTP/1.1 200 X-Fake-101: 101 OK\r\n\r\n")
            await writer.drain()
            writer.close()

        srv = await asyncio.start_server(_spoof_handler, "127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        try:
            client = MobileCLIRPCClient(f"ws://127.0.0.1:{port}/rpc", timeout_seconds=2.0)
            with pytest.raises(MobileCLITransportError, match="rejected upgrade"):
                await client.connect()
        finally:
            srv.close()
            await srv.wait_closed()

        # Cancellation leak check
        mock_client = MobileCLIRPCClient("ws://127.0.0.1:1/rpc", timeout_seconds=5.0)
        mock_client._closed = False

        class _FakeWriter:
            def write(self, _data: bytes) -> None:
                return None

            async def drain(self) -> None:
                return None

            def close(self) -> None:
                return None

        mock_client._writer = _FakeWriter()  # type: ignore[assignment]
        task = asyncio.create_task(mock_client.call("device.list"))
        await asyncio.sleep(0.05)
        assert len(mock_client._pending) == 1
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert len(mock_client._pending) == 0

    asyncio.run(_ws_checks())

    # 4. Mobilewright adapter fails fast on empty hostname & TS bridge malformed JSON errors cleanly
    mob_adapter = MobilewrightEnginePlugin().qamesh_register_engines()[0]
    mob_ctx = EngineContext(
        run_id="mob_bad_url",
        trace_id="e" * 32,
        project_name="p",
        environment="test",
        artifacts_dir=tmp_path / "mob_art",
    )
    mob_adapter.setup(mob_ctx)
    with pytest.raises(ValueError, match="missing hostname"):
        mob_adapter.execute(
            ExecutionRequest(
                run_id="mob_bad_url",
                trace_id="e" * 32,
                options={"mode": "native", "ws_url": "ws:///nohost", "auto_start_daemon": True},
            ),
            mob_ctx,
        )

    bad_ts = tmp_path / "bad_mob_ts.py"
    bad_ts.write_text(
        "import os\nfrom pathlib import Path\n"
        "Path(os.environ['MOBILEWRIGHT_JSON_OUTPUT_NAME']).write_text("
        "'{broken', encoding='utf-8')\n",
        encoding="utf-8",
    )
    ts_res = mob_adapter.execute(
        ExecutionRequest(
            run_id="mob_bad_ts",
            trace_id="e" * 32,
            options={"mode": "ts_bridge", "ts_command": [sys.executable, str(bad_ts)]},
        ),
        mob_ctx,
    )
    assert ts_res.status == RunStatus.ERROR
    assert ts_res.events[0].error is not None
    assert ts_res.events[0].error.error_type == "MobilewrightReportParseError"

    # 5. Playwright native deadline clamps high step timeout_ms -> emits TimeoutError ERROR promptly
    pw_store = SQLiteStore(cfg.storage.sqlite_path)
    try:
        t0 = time.monotonic()
        pw_run, pw_events = ExecutionRunner(config=cfg, registry=reg, store=pw_store).run(
            engines=["playwright"],
            timeout_seconds=2.0,
            engine_options_override={
                "playwright": {
                    "mode": "native",
                    "headless": True,
                    "timeout_ms": 15000,
                    "capture_screenshot": "never",
                    "capture_trace": "never",
                    "scenarios": [
                        {
                            "name": "clamped_wait",
                            "actions": [
                                {"action": "goto", "url": "data:text/html,<p>ok</p>"},
                                {"action": "wait_for_selector", "selector": "#never-rendered"},
                            ],
                        }
                    ],
                }
            },
        )
        elapsed = time.monotonic() - t0
        assert elapsed < 7.0
        assert pw_run.status == RunStatus.ERROR
        assert any(
            ev.status == EventStatus.ERROR
            and ev.error is not None
            and ev.error.error_type == "TimeoutError"
            for ev in pw_events
        )
    finally:
        pw_store.close()


@pytest.mark.integration
def test_explore_select_capture_replay_cross_origin_trace_and_static_run_id(
    tmp_path: Path,
) -> None:
    ext_hits: list[str] = []
    same_headers: list[dict[str, str]] = []

    class _ExtHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return None

        def do_GET(self) -> None:
            ext_hits.append(
                self.headers.get("traceparent", "") + "|" + self.headers.get("tracestate", "")
            )
            body = b"<html><body>External</body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    ext_srv = ThreadingHTTPServer(("127.0.0.1", 0), _ExtHandler)
    ext_port = ext_srv.server_address[1]
    ext_thread = threading.Thread(target=ext_srv.serve_forever, daemon=True)
    ext_thread.start()

    class _AppHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return None

        def do_GET(self) -> None:
            if self.path == "/redirect-ext":
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{ext_port}/landed")
                self.end_headers()
                return
            if self.path == "/api/ping":
                same_headers.append({k.lower(): v for k, v in self.headers.items()})
                body = b'{"ok": true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            html = (
                "<!doctype html><html><body>"
                "<select id='tier'><option value=''>Choose</option>"
                "<option value='pro'>Pro</option></select>"
                "<a id='mailto-link' href='mailto:qa@example.com'>Mail</a>"
                f"<a id='proto-ext' href='//127.0.0.1:{ext_port}/offsite'>Offsite</a>"
                "<button id='go-btn' "
                "onclick=\"fetch('/api/ping');"
                "document.getElementById('out').textContent='ok'\">Go</button>"
                "<div id='out'>idle</div>"
                "</body></html>"
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)

    app_srv = ThreadingHTTPServer(("127.0.0.1", 0), _AppHandler)
    app_port = app_srv.server_address[1]
    app_thread = threading.Thread(target=app_srv.serve_forever, daemon=True)
    app_thread.start()

    try:
        # 1. Cross-origin 302 redirect via ApiEngineAdapter strips traceparent/tracestate off-origin
        _cfg_path, cfg = _make_cfg(tmp_path)
        reg = PluginRegistry()
        reg.register_plugin(ApiEnginePlugin(), name="api")
        reg.register_plugin(DummyEnginePlugin(), name="dummy")
        store = SQLiteStore(cfg.storage.sqlite_path)
        runner = ExecutionRunner(config=cfg, registry=reg, store=store)
        try:
            api_run, _ = runner.run(
                engines=["api"],
                engine_options_override={
                    "api": {
                        "mode": "httpx",
                        "base_url": f"http://127.0.0.1:{app_port}",
                        "follow_redirects": True,
                        "requests": [
                            {"name": "redir_ext", "method": "GET", "url": "/redirect-ext"}
                        ],
                    }
                },
            )
            assert api_run.status == RunStatus.PASSED
            assert ext_hits == ["|"]  # No traceparent or tracestate leaked on off-origin redirect!
            ext_hits.clear()

            # Seed two runs and verify static bundle --run-id scopes trends to that run
            r1, _ = runner.run(engines=["dummy"])
            r2, _ = runner.run(engines=["dummy"])
            bundle_out = tmp_path / "bundle_r1"
            export_static_bundle(
                cfg,
                store,
                reg,
                output_dir=bundle_out,
                run_id=r1.run_id,
                root_dir=tmp_path,
            )
            manifest = json.loads(
                (bundle_out / "data" / "manifest.json").read_text(encoding="utf-8")
            )
            recent_ids = [item["run_id"] for item in manifest["trends"]["recent_runs"]]
            assert recent_ids == [r1.run_id]
            assert r2.run_id not in recent_ids
        finally:
            store.close()

        # 2. Explore handles <select>, decouples capture_screenshots, ignores mailto/ext //,
        # and replays cleanly with goto/select/click
        exp_ctx = EngineContext(
            run_id="exp_sel",
            trace_id="f" * 32,
            project_name="p",
            environment="test",
            artifacts_dir=tmp_path / "exp_art",
        )
        from qamesh.engines.explore.models import ExploreEngineOptions

        trace, refs, _ = run_web_persona_exploration(
            start_url=f"http://127.0.0.1:{app_port}/",
            persona=PersonaSpec(name="sel_bot", max_steps=4, is_mobile=True, has_touch=True),
            opts=ExploreEngineOptions(
                capture_screenshots=True,
                run_visual_qa=False,
                propagate_traceparent=True,
            ),
            trace_id="f" * 32,
            run_id="exp_sel",
            span_id="1" * 16,
            artifacts_root=exp_ctx.artifacts_dir,
            context=exp_ctx,
        )
        assert any(Path(r.path).name == "step_00_initial.png" for r in refs)
        assert any(step.action == "select" and step.value == "pro" for step in trace.steps)
        assert ext_hits == []  # Did not navigate to offsite // protocol-relative link!
        assert any(h.get("traceparent", "").startswith("00-" + ("f" * 32)) for h in same_headers)

        rep = replay_exploration_trace(
            trace=trace,
            opts=ExploreEngineOptions(capture_screenshots=False),
            trace_id="f" * 32,
            run_id="exp_sel",
            span_id="2" * 16,
            artifacts_root=exp_ctx.artifacts_dir,
            context=exp_ctx,
        )
        assert rep["status"] == "passed"
        assert rep["steps_replayed"] == len(trace.steps)
    finally:
        app_srv.shutdown()
        app_srv.server_close()
        ext_srv.shutdown()
        ext_srv.server_close()
