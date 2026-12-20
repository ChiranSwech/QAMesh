"""End-to-end Phase 4 integration tests (Mobilewright RPC/TS + Accessibility + MCP)."""

from __future__ import annotations

import asyncio
import base64
import json
import sys
import threading
from collections.abc import Iterator
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from qamesh.core.config import (
    EngineInstanceConfig,
    ExecutionConfig,
    PermissionProfile,
    QAMeshConfig,
    StorageConfig,
)
from qamesh.core.events import EventStatus, EvidenceKind, LayerType, RunStatus
from qamesh.core.execution import ExecutionRunner
from qamesh.core.plugins import PluginRegistry
from qamesh.core.storage import SQLiteStore
from qamesh.engines.mobilewright.ws_rpc import (
    build_ws_frame,
    expected_ws_accept,
    read_ws_frame,
)
from qamesh.mcp.server import create_mcp_server

_PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


@dataclass
class MockMobileCLIServer:
    ws_url: str
    rpc_calls: list[dict[str, Any]] = field(default_factory=list)
    fail_on_selector: str | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock)


@pytest.fixture()
def mock_mobilecli_server() -> Iterator[MockMobileCLIServer]:
    """Run an in-process RFC-6455 WebSocket JSON-RPC 2.0 server mimicking mobilecli."""
    state = MockMobileCLIServer(ws_url="")
    ready = threading.Event()
    stop_event_holder: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = []

    async def _handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw_headers = await reader.readuntil(b"\r\n\r\n")
            lines = raw_headers.decode("latin-1").split("\r\n")
            headers: dict[str, str] = {}
            for line in lines[1:]:
                if ":" in line:
                    k, _, v = line.partition(":")
                    headers[k.strip().lower()] = v.strip()
            accept = expected_ws_accept(headers["sec-websocket-key"])
            resp = (
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
            )
            writer.write(resp.encode("latin-1"))
            await writer.drain()

            session_counter = 0
            while True:
                _, opcode, payload = await read_ws_frame(reader)
                if opcode == 0x8:
                    writer.write(build_ws_frame(0x8, b"", masked=False))
                    await writer.drain()
                    break
                if opcode == 0x9:
                    writer.write(build_ws_frame(0xA, payload, masked=False))
                    await writer.drain()
                    continue
                if opcode != 0x1:
                    continue

                req = json.loads(payload.decode("utf-8"))
                req_id = req.get("id")
                method = req.get("method")
                params = req.get("params") or {}
                with state._lock:
                    state.rpc_calls.append({"method": method, "params": params})

                rpc_response: dict[str, Any]
                if method == "device.list":
                    rpc_response = {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "devices": [
                                {"id": "emu-5554", "platform": "android", "model": "Pixel 8"},
                                {"id": "sim-iphone15", "platform": "ios", "model": "iPhone 15"},
                            ]
                        },
                    }
                elif method == "session.start":
                    session_counter += 1
                    profile = params.get("profile") or {}
                    rpc_response = {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "session_id": f"mob-sess-{session_counter}",
                            "device_info": {
                                "os_version": profile.get("os_version", "15"),
                                "session_id": f"mob-sess-{session_counter}",
                            },
                        },
                    }
                elif method == "action.execute":
                    if state.fail_on_selector and params.get("selector") == state.fail_on_selector:
                        rpc_response = {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "error": {
                                "code": -32001,
                                "message": f"Element not found: {state.fail_on_selector}",
                            },
                        }
                    else:
                        rpc_response = {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "result": {
                                "ok": True,
                                "traceparent": params.get("traceparent"),
                                "api_token": "Bearer secret-mobile-token",
                            },
                        }
                elif method == "device.screenshot":
                    rpc_response = {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {"png_base64": base64.b64encode(_PNG_1X1).decode("ascii")},
                    }
                elif method == "device.ui_tree":
                    rpc_response = {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "role": "Application",
                            "auth_secret": "do-not-leak-tree-token",
                            "children": [{"role": "Button", "label": "Checkout"}],
                        },
                    }
                elif method == "session.end":
                    rpc_response = {"jsonrpc": "2.0", "id": req_id, "result": {"closed": True}}
                else:
                    rpc_response = {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32601, "message": f"Unknown method {method}"},
                    }

                writer.write(
                    build_ws_frame(0x1, json.dumps(rpc_response).encode("utf-8"), masked=False)
                )
                await writer.drain()
        except Exception:
            pass
        finally:
            writer.close()
            with suppress(Exception):
                await writer.wait_closed()

    def _thread_main() -> None:
        async def _serve() -> None:
            server = await asyncio.start_server(_handle_client, "127.0.0.1", 0)
            sock = server.sockets[0]
            port = sock.getsockname()[1]
            state.ws_url = f"ws://127.0.0.1:{port}/rpc"
            stop_ev = asyncio.Event()
            stop_event_holder.append((asyncio.get_running_loop(), stop_ev))
            ready.set()
            await stop_ev.wait()
            server.close()
            await server.wait_closed()

        asyncio.run(_serve())

    thread = threading.Thread(target=_thread_main, daemon=True)
    thread.start()
    ready.wait(timeout=5.0)
    try:
        yield state
    finally:
        if stop_event_holder:
            loop, ev = stop_event_holder[0]
            loop.call_soon_threadsafe(ev.set)
        thread.join(timeout=3.0)


@pytest.mark.integration
def test_mobilewright_native_ws_rpc_multi_device_and_redaction(
    tmp_path: Path,
    mock_mobilecli_server: MockMobileCLIServer,
    phase4_registry: PluginRegistry,
) -> None:
    cfg = QAMeshConfig(
        project_name="mobile-e2e",
        environment="test",
        storage=StorageConfig(sqlite_path=tmp_path / "qamesh.db"),
        execution=ExecutionConfig(artifacts_dir=tmp_path / "artifacts"),
        engines={
            "mobile": EngineInstanceConfig(
                enabled=True,
                options={
                    "mode": "native",
                    "ws_url": mock_mobilecli_server.ws_url,
                    "device_profiles": [
                        {
                            "name": "pixel_android",
                            "platform": "android",
                            "device_id": "emu-5554",
                            "os_version": "15",
                            "viewport_width": 412,
                            "viewport_height": 915,
                        },
                        {
                            "name": "iphone_ios",
                            "platform": "ios",
                            "device_id": "sim-iphone15",
                            "os_version": "18.2",
                            "viewport_width": 393,
                            "viewport_height": 852,
                        },
                    ],
                    "scenarios": [
                        {
                            "name": "checkout_tap",
                            "actions": [
                                {"action": "launch_app", "app_id": "com.example.shop"},
                                {"action": "tap", "selector": "pay_btn", "selector_type": "id"},
                                {"action": "screenshot", "name": "after_tap"},
                            ],
                        }
                    ],
                },
            )
        },
    )

    store = SQLiteStore(cfg.storage.sqlite_path)
    runner = ExecutionRunner(config=cfg, registry=phase4_registry, store=store)
    try:
        run_record, events = runner.run(engines=["mobile"], suite_name="mobile-regression")
        assert run_record.status == RunStatus.PASSED
        assert len(events) == 2

        by_profile = {ev.device_info["profile_name"]: ev for ev in events}
        assert set(by_profile) == {"pixel_android", "iphone_ios"}
        assert by_profile["pixel_android"].device_info["platform"] == "android"
        assert by_profile["iphone_ios"].device_info["platform"] == "ios"

        for ev in events:
            assert ev.layer == LayerType.MOBILE
            assert ev.metadata["traceparent"] in ev.metadata["correlated_traceparents"]
            kinds = {ref.kind for ref in ev.evidence}
            assert {
                EvidenceKind.SCREENSHOT,
                EvidenceKind.ACCESSIBILITY_TREE,
                EvidenceKind.LOG,
            }.issubset(kinds)
            for ref in ev.evidence:
                if ref.media_type == "application/json":
                    text = Path(ref.path).read_text(encoding="utf-8")
                    assert "secret-mobile-token" not in text
                    assert "do-not-leak-tree-token" not in text
                    assert "***REDACTED***" in text
    finally:
        store.close()


@pytest.mark.integration
def test_accessibility_in_session_axe_geometry_rtl_auth_and_pa11y(
    tmp_path: Path,
    local_test_server: Any,
    phase4_registry: PluginRegistry,
) -> None:
    cfg = QAMeshConfig(
        project_name="a11y-e2e",
        environment="test",
        storage=StorageConfig(sqlite_path=tmp_path / "qamesh.db"),
        execution=ExecutionConfig(artifacts_dir=tmp_path / "artifacts"),
    )
    store = SQLiteStore(cfg.storage.sqlite_path)
    runner = ExecutionRunner(config=cfg, registry=phase4_registry, store=store)

    try:
        # 1. Clean multi-profile desktop + mobile accessibility & geometry pass
        pass_run, pass_events = runner.run(
            engines=["accessibility"],
            suite_name="clean-matrix",
            engine_options_override={
                "accessibility": {
                    "mode": "playwright_axe",
                    "browser": "chromium",
                    "headless": True,
                    "base_url": local_test_server.base_url,
                    "device_profiles": [
                        {"name": "desktop_1280", "viewport_width": 1280, "viewport_height": 720},
                        {
                            "name": "mobile_390",
                            "viewport_width": 390,
                            "viewport_height": 844,
                            "is_mobile": True,
                            "has_touch": True,
                            "min_touch_target_px": 24,
                        },
                    ],
                    "targets": [{"name": "clean_home", "url": "/a11y-clean"}],
                }
            },
        )
        assert pass_run.status == RunStatus.PASSED
        assert len(pass_events) == 2
        assert all(ev.metrics["a11y_violations"] == 0.0 for ev in pass_events)
        assert all(ev.metrics["geometry_issues"] == 0.0 for ev in pass_events)

        # 2. Deliberate WCAG + overlap + clipping + small touch target defects must FAIL
        fail_run, fail_events = runner.run(
            engines=["accessibility"],
            suite_name="broken-a11y",
            engine_options_override={
                "accessibility": {
                    "mode": "playwright_axe",
                    "browser": "chromium",
                    "headless": True,
                    "base_url": local_test_server.base_url,
                    "targets": [{"name": "broken_page", "url": "/a11y-issues"}],
                }
            },
        )
        assert fail_run.status == RunStatus.FAILED
        assert len(fail_events) == 1
        fev = fail_events[0]
        assert fev.status == EventStatus.FAILED
        assert fev.metrics["a11y_blocking_violations"] >= 4.0
        assert fev.metrics["overlap_issues"] >= 1.0
        assert fev.metrics["clipping_issues"] >= 1.0
        assert fev.metrics["touch_target_issues"] >= 1.0
        assert fev.error is not None
        assert fev.error.error_type == "AccessibilityAuditError"
        a11y_refs = [r for r in fev.evidence if r.kind == EvidenceKind.ACCESSIBILITY_TREE]
        assert len(a11y_refs) == 1
        report_json = json.loads(Path(a11y_refs[0].path).read_text(encoding="utf-8"))
        rule_ids = {v["id"] for v in report_json["violations"]}
        assert {"html-has-lang", "image-alt", "label", "button-name"}.issubset(rule_ids)

        # 3. Single-session authenticated setup_actions + RTL geometry + external axe script path
        rtl_ok_run, rtl_ok_events = runner.run(
            engines=["accessibility"],
            suite_name="rtl-and-auth",
            engine_options_override={
                "accessibility": {
                    "mode": "playwright_axe",
                    "browser": "chromium",
                    "headless": True,
                    "base_url": local_test_server.base_url,
                    "device_profiles": [
                        {
                            "name": "arabic_rtl",
                            "viewport_width": 800,
                            "viewport_height": 600,
                            "rtl": True,
                        }
                    ],
                    "targets": [
                        {"name": "rtl_home", "url": "/a11y-rtl"},
                        {
                            "name": "authed_state",
                            "url": "/a11y-auth",
                            "setup_actions": [
                                {"action": "fill", "selector": "#user-field", "value": "alice"},
                                {"action": "click", "selector": "#login-submit"},
                                {
                                    "action": "assert_text",
                                    "selector": "#auth-status",
                                    "text": "signed-in",
                                },
                            ],
                        },
                    ],
                }
            },
        )
        assert (
            rtl_ok_run.status == RunStatus.FAILED
        )  # second target lacks dir="rtl" under RTL profile
        rtl_by_name = {ev.test_case: ev for ev in rtl_ok_events}
        assert rtl_by_name["rtl_home [arabic_rtl]"].status == EventStatus.PASSED
        assert rtl_by_name["authed_state [arabic_rtl]"].status == EventStatus.FAILED
        assert rtl_by_name["authed_state [arabic_rtl]"].metrics["rtl_issues"] >= 1.0

        # 4. External axe.min.js injection hook (verified with local stub matching window.axe.run)
        fake_axe = tmp_path / "axe.min.js"
        fake_axe.write_text(
            """
window.axe = {
  run: async () => ({
    violations: [{ id: "custom-axe-rule", impact: "serious", nodes: [{ target: ["main"] }] }],
    incomplete: [],
    passes: [{ id: "bypass" }]
  })
};
""",
            encoding="utf-8",
        )
        axe_inject_run, axe_inject_events = runner.run(
            engines=["accessibility"],
            suite_name="custom-axe-js",
            engine_options_override={
                "accessibility": {
                    "mode": "playwright_axe",
                    "browser": "chromium",
                    "headless": True,
                    "base_url": local_test_server.base_url,
                    "axe_script_path": str(fake_axe),
                    "targets": [{"name": "clean_page", "url": "/a11y-clean"}],
                }
            },
        )
        assert axe_inject_run.status == RunStatus.FAILED
        assert axe_inject_events[0].metadata["scanner"] == "axe-core"
        assert "custom-axe-rule" in (
            axe_inject_events[0].error.message if axe_inject_events[0].error else ""
        )

        # 5. Optional Pa11y CLI bridge with JSON issues and exit code 2
        pa11y_stub = tmp_path / "pa11y_stub.py"
        pa11y_stub.write_text(
            """
import json, sys
print(json.dumps([
  {
    "code": "WCAG2AA.Principle1.Guideline1_1",
    "type": "error",
    "message": "Missing alt",
    "selector": "img"
  }
]))
sys.exit(2)
""",
            encoding="utf-8",
        )
        pa11y_run, pa11y_events = runner.run(
            engines=["accessibility"],
            suite_name="pa11y-stub",
            engine_options_override={
                "accessibility": {
                    "mode": "pa11y",
                    "base_url": local_test_server.base_url,
                    "targets": [{"name": "home_pa11y", "url": "/a11y-clean"}],
                    "pa11y_command": [sys.executable, str(pa11y_stub), "{url}"],
                }
            },
        )
        assert pa11y_run.status == RunStatus.FAILED
        assert pa11y_events[0].metrics["a11y_errors"] == 1.0
        assert pa11y_events[0].evidence[0].kind == EvidenceKind.ACCESSIBILITY_TREE
    finally:
        store.close()


@pytest.mark.integration
def test_playwright_in_session_audit_and_pytest_fixture(
    tmp_path: Path,
    local_test_server: Any,
    phase4_registry: PluginRegistry,
) -> None:
    pytest_a11y = tmp_path / "test_in_session_a11y.py"
    pytest_a11y.write_text(
        f"""
def test_page_passes_in_session_a11y(qamesh_page, qamesh_audit_accessibility):
    qamesh_page.goto("{local_test_server.base_url}/a11y-clean")
    report = qamesh_audit_accessibility(qamesh_page, assert_clean=True)
    assert report["counts"]["violations"] == 0
""",
        encoding="utf-8",
    )

    cfg = QAMeshConfig(
        project_name="pw-a11y",
        environment="test",
        storage=StorageConfig(sqlite_path=tmp_path / "qamesh.db"),
        execution=ExecutionConfig(artifacts_dir=tmp_path / "artifacts"),
    )
    store = SQLiteStore(cfg.storage.sqlite_path)
    runner = ExecutionRunner(config=cfg, registry=phase4_registry, store=store)
    try:
        native_run, native_events = runner.run(
            engines=["playwright"],
            engine_options_override={
                "playwright": {
                    "mode": "native",
                    "base_url": local_test_server.base_url,
                    "scenarios": [
                        {
                            "name": "native_with_a11y",
                            "url": "/a11y-clean",
                            "audit_accessibility": True,
                        }
                    ],
                }
            },
        )
        assert native_run.status == RunStatus.PASSED
        assert any(r.kind == EvidenceKind.ACCESSIBILITY_TREE for r in native_events[0].evidence)

        py_run, py_events = runner.run(
            engines=["playwright"],
            engine_options_override={
                "playwright": {
                    "mode": "pytest",
                    "pytest_paths": [str(pytest_a11y)],
                }
            },
        )
        assert py_run.status == RunStatus.PASSED
        assert any(r.kind == EvidenceKind.ACCESSIBILITY_TREE for r in py_events[0].evidence)
    finally:
        store.close()


@pytest.mark.integration
def test_mcp_phase4_mobile_accessibility_compare_devices_and_resource(
    tmp_path: Path,
    local_test_server: Any,
    mock_mobilecli_server: MockMobileCLIServer,
) -> None:
    cfg_path = tmp_path / "qamesh.yaml"
    db_path = tmp_path / "data" / "qamesh.db"
    artifacts_dir = tmp_path / "artifacts"
    cfg_path.write_text(
        f"""
version: "1"
project_name: mcp-phase4
environment: test
storage:
  sqlite_path: "{db_path.as_posix()}"
execution:
  artifacts_dir: "{artifacts_dir.as_posix()}"
mcp:
  permission_profile: execute
engines:
  mobile:
    enabled: true
    options:
      mode: native
      ws_url: "{mock_mobilecli_server.ws_url}"
      device_profiles:
        - name: galaxy_s24
          platform: android
          device_id: emu-5554
          viewport_width: 412
          viewport_height: 915
      scenarios:
        - name: mob_smoke
          actions:
            - action: tap
              selector: start_btn
  accessibility:
    enabled: true
    options:
      mode: playwright_axe
      base_url: "{local_test_server.base_url}"
      device_profiles:
        - name: desktop_1280
          viewport_width: 1280
          viewport_height: 720
      targets:
        - name: clean_home
          url: "/a11y-clean"
""",
        encoding="utf-8",
    )

    def _extract_structured(result: Any) -> dict[str, Any]:
        if getattr(result, "structured_content", None) is not None:
            return dict(result.structured_content)
        if getattr(result, "structuredContent", None) is not None:
            return dict(result.structuredContent)
        return dict(json.loads(result.content[0].text))

    server = create_mcp_server(
        config_path=cfg_path,
        root_dir=tmp_path,
        permission_profile=PermissionProfile.EXECUTE,
    )

    async def _run() -> None:
        tools = {t.name for t in await server.list_tools()}
        assert {"run_mobile_suite", "scan_accessibility", "compare_devices"}.issubset(tools)
        resources = {str(r.uri) for r in await server.list_resources()}
        assert "qamesh://devices" in resources
        prompts = {p.name for p in await server.list_prompts()}
        assert "accessibility-audit" in prompts

        mob_raw = _extract_structured(await server.call_tool("run_mobile_suite", {}))
        assert mob_raw["status"] == "passed"

        a11y_raw = _extract_structured(await server.call_tool("scan_accessibility", {}))
        assert a11y_raw["status"] == "passed"

        cmp_raw = _extract_structured(await server.call_tool("compare_devices", {}))
        profiles = {d["device_profile"] for d in cmp_raw["devices"]}
        assert {"galaxy_s24", "desktop_1280"}.issubset(profiles)

        dev_contents = await server.read_resource("qamesh://devices")
        dev_data = json.loads(str(dev_contents[0].content))
        assert "galaxy_s24" in dev_data["observed_devices"]
        assert "desktop_1280" in dev_data["observed_devices"]

        ro_server = create_mcp_server(
            config_path=cfg_path,
            root_dir=tmp_path,
            permission_profile=PermissionProfile.READ_ONLY,
        )
        from mcp.server.mcpserver.exceptions import ToolError

        with pytest.raises(ToolError):
            await ro_server.call_tool("run_mobile_suite", {})
        with pytest.raises(ToolError):
            await ro_server.call_tool("scan_accessibility", {})

    asyncio.run(_run())
