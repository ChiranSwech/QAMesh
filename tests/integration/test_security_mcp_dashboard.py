"""Integration tests for Sprint 1 MCP security, HTTP auth/Origin, and secret redaction."""

from __future__ import annotations

import asyncio
import json
import socket
import sys
import threading
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.server.mcpserver.exceptions import ToolError
from typer.testing import CliRunner

from qamesh.cli.app import app
from qamesh.core.config import PermissionProfile, QAMeshConfig, load_config
from qamesh.core.events import (
    EventSchemaV1,
    EventStatus,
    EvidenceKind,
    EvidenceRef,
    ExecutionError,
    LayerType,
    RunRecord,
    RunStatus,
)
from qamesh.core.storage import SQLiteStore
from qamesh.dashboard import create_dashboard_server, export_static_bundle
from qamesh.mcp.server import create_mcp_http_app, create_mcp_server

cli_runner = CliRunner()


def _write_cfg(tmp_path: Path) -> Path:
    cfg_path = tmp_path / "qamesh.yaml"
    db_path = tmp_path / "data" / "qamesh.db"
    artifacts_dir = tmp_path / "artifacts"
    cfg_path.write_text(
        f"""
version: "1"
project_name: sec-e2e
environment: test
storage:
  sqlite_path: "{db_path.as_posix()}"
execution:
  artifacts_dir: "{artifacts_dir.as_posix()}"
mcp:
  permission_profile: execute
engines:
  dummy:
    enabled: true
    options:
      scenario: pass
""",
        encoding="utf-8",
    )
    return cfg_path


@pytest.mark.integration
def test_mcp_blocks_command_overrides_and_path_traversal_and_fixes_annotations(
    tmp_path: Path,
) -> None:
    cfg_path = _write_cfg(tmp_path)
    outside_trace = tmp_path.parent / f"outside_{tmp_path.name}.json"
    outside_trace.write_text(
        json.dumps({"target_url": "http://127.0.0.1", "persona": "p", "steps": []}),
        encoding="utf-8",
    )
    try:
        server = create_mcp_server(
            config_path=cfg_path,
            root_dir=tmp_path,
            permission_profile=PermissionProfile.EXECUTE,
        )

        async def _check() -> None:
            tools = {t.name: t for t in await server.list_tools()}
            assert tools["open_report"].annotations is not None
            assert tools["open_report"].annotations.read_only_hint is False

            # Blocked binary/command overrides under execute profile
            with pytest.raises(ToolError, match="command/binary"):
                await server.call_tool(
                    "run_suite",
                    {
                        "engines": ["k6"],
                        "options_override": {
                            "k6": {"k6_command": [sys.executable, "-c", "print('pwn')"]}
                        },
                    },
                )

            with pytest.raises(ToolError, match="command/binary"):
                await server.call_tool(
                    "run_test",
                    {
                        "engine": "playwright",
                        "test_filter": "smoke",
                        "options_override": {"ts_command": [sys.executable, "-c", "print('pwn')"]},
                    },
                )

            # Benign override still works cleanly
            ok = await server.call_tool(
                "run_suite",
                {"engines": ["dummy"], "options_override": {"dummy": {"scenario": "pass"}}},
            )
            assert not ok.is_error

            # Path traversal outside workspace blocked on read tools too
            with pytest.raises(ToolError, match="workspace or artifacts"):
                await server.call_tool("replay_exploration", {"trace_path": str(outside_trace)})

            with pytest.raises(ToolError, match="workspace or artifacts"):
                await server.call_tool("generate_test_draft", {"trace_path": str(outside_trace)})

            with pytest.raises(ToolError, match="workspace or artifacts"):
                await server.call_tool("run_api_tests", {"pytest_paths": ["../outside_tests"]})

            with pytest.raises(ToolError, match="workspace or artifacts"):
                await server.call_tool(
                    "run_k6_profile",
                    {"profiles": [{"name": "p", "script_path": "../outside.js"}]},
                )

        asyncio.run(_check())
    finally:
        outside_trace.unlink(missing_ok=True)


@pytest.mark.integration
def test_mcp_and_dashboard_remote_http_fail_closed_and_enforce_auth_and_origin(
    tmp_path: Path,
) -> None:
    cfg_path = _write_cfg(tmp_path)
    cfg = load_config(config_path=cfg_path)

    # CLI refuses wildcard binds without allowlist and non-loopback binds without auth
    mcp_wild_fail = cli_runner.invoke(
        app,
        [
            "mcp",
            "serve",
            "--transport",
            "streamable-http",
            "--host",
            "0.0.0.0",
            "--config",
            str(cfg_path),
        ],
    )
    assert mcp_wild_fail.exit_code == 2
    assert "Host allowlist" in mcp_wild_fail.output

    mcp_fail = cli_runner.invoke(
        app,
        [
            "mcp",
            "serve",
            "--transport",
            "streamable-http",
            "--host",
            "0.0.0.0",
            "--allowed-host",
            "qa.internal",
            "--config",
            str(cfg_path),
        ],
    )
    assert mcp_fail.exit_code == 2
    assert "auth-token" in mcp_fail.output

    dash_fail = cli_runner.invoke(
        app,
        [
            "report",
            "serve",
            "--host",
            "0.0.0.0",
            "--allowed-host",
            "qa.internal",
            "--config",
            str(cfg_path),
        ],
    )
    assert dash_fail.exit_code == 2
    assert "auth-token" in dash_fail.output

    # Programmatic non-loopback fails closed
    mcp_srv = create_mcp_server(config_path=cfg_path, root_dir=tmp_path)
    with pytest.raises(ValueError, match="Refusing to bind"):
        create_mcp_http_app(mcp_srv, host="0.0.0.0")
    with pytest.raises(ValueError, match="Refusing to bind"):
        create_dashboard_server(cfg, host="0.0.0.0", root_dir=tmp_path)

    # Wildcard bind without explicit allowed_hosts fails closed even when auth_token is present
    with pytest.raises(ValueError, match="Host allowlist"):
        create_mcp_http_app(mcp_srv, host="0.0.0.0", auth_token="remote-mcp-token-xyz")
    with pytest.raises(ValueError, match="Host allowlist"):
        create_dashboard_server(
            cfg, host="0.0.0.0", auth_token="remote-dash-token", root_dir=tmp_path
        )

    # Authenticated non-loopback MCP HTTP app checks Host allowlist, Bearer token & Origin cleanly
    token = "remote-mcp-token-xyz"
    secured_app = create_mcp_http_app(
        mcp_srv,
        host="0.0.0.0",
        auth_token=token,
        allowed_hosts=("127.0.0.1:*",),
    )
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        mcp_port = int(sock.getsockname()[1])

    uv_srv = uvicorn.Server(
        uvicorn.Config(secured_app, host="127.0.0.1", port=mcp_port, log_level="warning")
    )

    async def _verify_mcp_http() -> None:
        task = asyncio.create_task(uv_srv.serve())
        try:
            for _ in range(100):
                if uv_srv.started:
                    break
                await asyncio.sleep(0.05)
            assert uv_srv.started

            url = f"http://127.0.0.1:{mcp_port}/mcp"
            async with httpx.AsyncClient() as http:
                unauth = await http.post(
                    url, json={"jsonrpc": "2.0", "id": 1, "method": "initialize"}
                )
                assert unauth.status_code == 401

                bad_tok = await http.post(
                    url,
                    headers={"Authorization": "Bearer wrong-token"},
                    json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
                )
                assert bad_tok.status_code == 401

                bad_origin = await http.post(
                    url,
                    headers={"Authorization": f"Bearer {token}", "Origin": "https://evil.example"},
                    json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
                )
                assert bad_origin.status_code == 403

            async with (
                httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as auth_client,
                streamable_http_client(url, http_client=cast(Any, auth_client)) as (
                    read_s,
                    write_s,
                ),
                ClientSession(read_s, write_s) as session,
            ):
                init_res = await session.initialize()
                assert init_res.server_info.name == "qamesh"
                res = await session.call_tool("list_engines", {})
                assert not res.is_error
        finally:
            uv_srv.should_exit = True
            await task

    asyncio.run(_verify_mcp_http())


@pytest.mark.integration
def test_dashboard_auth_origin_and_end_to_end_plaintext_redaction(tmp_path: Path) -> None:
    cfg = QAMeshConfig.model_validate(
        {
            "version": "1",
            "project_name": "redaction-e2e",
            "storage": {"sqlite_path": tmp_path / "db.sqlite"},
            "execution": {"artifacts_dir": tmp_path / "artifacts"},
        }
    )
    log_path = tmp_path / "artifacts" / "console-leak.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text(
        "Console error: Authorization: Bearer console-jwt-111\n"
        "Webhook: https://user:console-pw-222@hooks.test/api?token=console-tok-333\n",
        encoding="utf-8",
    )

    store = SQLiteStore(cfg.storage.sqlite_path)
    store.initialize()
    try:
        run = RunRecord(
            run_id="r-dash-sec",
            project_name="redaction-e2e",
            engines=["api"],
            status=RunStatus.FAILED,
            total_events=1,
            failed_events=1,
        )
        ev = EventSchemaV1(
            run_id="r-dash-sec",
            trace_id=run.trace_id,
            engine_name="api",
            layer=LayerType.API,
            suite_name="sec",
            test_case="test_leak_check",
            status=EventStatus.FAILED,
            evidence=[
                EvidenceRef(
                    kind=EvidenceKind.LOG,
                    path=str(log_path),
                    media_type="text/plain",
                    description="Log with Bearer ev-desc-444",
                )
            ],
            error=ExecutionError(
                error_type="APIError",
                message="GET https://a:url-pw-555@api.test/x?api_key=url-ak-666",
                stack_trace="Authorization: Basic dXNlcjpzZWNyZXQ5OTk=",
            ),
            metadata={"extra_hdr": "X-API-Key: hdr-secret-777"},
        )
        store.create_run(run)
        store.save_events([ev])
    finally:
        store.close()

    dash_token = "dash-auth-secret"
    dash = create_dashboard_server(
        cfg,
        host="127.0.0.1",
        port=0,
        root_dir=tmp_path,
        auth_token=dash_token,
    )
    thread = threading.Thread(target=dash.serve_forever, daemon=True)
    thread.start()
    try:
        assert httpx.get(f"{dash.url}/api/overview", timeout=5.0).status_code == 401
        assert (
            httpx.get(
                f"{dash.url}/api/overview",
                headers={"Authorization": f"Bearer {dash_token}", "Origin": "https://evil.example"},
                timeout=5.0,
            ).status_code
            == 403
        )
        assert (
            httpx.get(
                f"{dash.url}/api/overview",
                headers={"Authorization": f"Bearer {dash_token}", "Host": "evil.example"},
                timeout=5.0,
            ).status_code
            == 421
        )

        auth_hdr = {"Authorization": f"Bearer {dash_token}"}
        run_resp = httpx.get(f"{dash.url}/api/runs/r-dash-sec", headers=auth_hdr, timeout=5.0)
        assert run_resp.status_code == 200
        fail_resp = httpx.get(
            f"{dash.url}/api/failures/{ev.event_id}", headers=auth_hdr, timeout=5.0
        )
        assert fail_resp.status_code == 200
        trace_resp = httpx.get(
            f"{dash.url}/api/traces/{run.trace_id}", headers=auth_hdr, timeout=5.0
        )
        assert trace_resp.status_code == 200
        log_resp = httpx.get(
            f"{dash.url}/api/evidence/{ev.evidence[0].evidence_id}", headers=auth_hdr, timeout=5.0
        )
        assert log_resp.status_code == 200

        combined_http_text = run_resp.text + fail_resp.text + trace_resp.text + log_resp.text
        for secret in (
            "console-jwt-111",
            "console-pw-222",
            "console-tok-333",
            "ev-desc-444",
            "url-pw-555",
            "url-ak-666",
            "dXNlcjpzZWNyZXQ5OTk=",
            "hdr-secret-777",
        ):
            assert secret not in combined_http_text
        assert "***REDACTED***" in log_resp.text
    finally:
        dash.shutdown()
        dash.close()
        thread.join(timeout=2.0)

    # Verify static export also redacts copied plain-text .log artifacts & JSON payloads
    bundle_dir = tmp_path / "static-out"
    store2 = SQLiteStore(cfg.storage.sqlite_path)
    store2.initialize()
    try:
        from qamesh.core.plugins import build_default_registry

        export_static_bundle(
            cfg,
            store2,
            build_default_registry(load_entrypoints=False),
            output_dir=bundle_dir,
            root_dir=tmp_path,
        )
    finally:
        store2.close()

    exported_text = "".join(
        p.read_text(encoding="utf-8", errors="ignore")
        for p in bundle_dir.rglob("*")
        if p.is_file() and p.suffix in {".json", ".log", ".html"}
    )
    for secret in (
        "console-jwt-111",
        "console-pw-222",
        "console-tok-333",
        "ev-desc-444",
        "url-pw-555",
        "url-ak-666",
        "dXNlcjpzZWNyZXQ5OTk=",
        "hdr-secret-777",
    ):
        assert secret not in exported_text
