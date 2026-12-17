"""End-to-end tests for Phase 2 QAMesh MCP Server (tools, resources, prompts, transports)."""

from __future__ import annotations

import asyncio
import json
import socket
import sys
from pathlib import Path
from typing import Any

import anyio
import pytest
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.server.mcpserver.exceptions import ToolError
from typer.testing import CliRunner

from qamesh.cli.app import app
from qamesh.core.config import PermissionProfile
from qamesh.mcp.server import create_mcp_server

cli_runner = CliRunner()


def _write_workspace(tmp_path: Path, base_url: str, *, profile: str = "execute") -> Path:
    (tmp_path / "tests" / "api").mkdir(parents=True, exist_ok=True)
    (tmp_path / "tests" / "api" / "test_sample_api.py").write_text(
        f"""
def test_api_from_mcp(qamesh_httpx_client):
    resp = qamesh_httpx_client.get("{base_url}/api/health")
    assert resp.status_code == 200
""",
        encoding="utf-8",
    )
    cfg_path = tmp_path / "qamesh.yaml"
    db_path = tmp_path / "data" / "qamesh.db"
    artifacts_dir = tmp_path / "artifacts"
    cfg_path.write_text(
        f"""
version: "1"
project_name: mcp-demo
environment: test
storage:
  sqlite_path: "{db_path.as_posix()}"
execution:
  artifacts_dir: "{artifacts_dir.as_posix()}"
mcp:
  permission_profile: {profile}
engines:
  api:
    enabled: true
    options:
      mode: httpx
      base_url: "{base_url}"
      default_headers:
        Authorization: "Bearer super-secret-mcp-token"
      requests:
        - name: health_ok
          method: GET
          url: "/api/health"
          expected_status: 200
  playwright:
    enabled: true
    options:
      mode: native
      browser: chromium
      headless: true
      base_url: "{base_url}"
      capture_screenshot: always
      capture_trace: on_failure
      scenarios:
        - name: demo_home
          actions:
            - action: goto
              url: "/"
            - action: assert_text
              selector: "#items"
              text: "widget:"
""",
        encoding="utf-8",
    )
    return cfg_path


def _extract_structured(result: Any) -> dict[str, Any]:
    if getattr(result, "structured_content", None) is not None:
        return dict(result.structured_content)
    if getattr(result, "structuredContent", None) is not None:
        return dict(result.structuredContent)
    text = result.content[0].text
    return dict(json.loads(text))


@pytest.mark.integration
def test_mcp_tools_resources_prompts_and_correlation(
    tmp_path: Path,
    local_test_server: Any,
) -> None:
    cfg_path = _write_workspace(tmp_path, local_test_server.base_url)
    server = create_mcp_server(
        config_path=cfg_path,
        root_dir=tmp_path,
        permission_profile=PermissionProfile.EXECUTE,
    )

    async def _exercise() -> None:
        tools = await server.list_tools()
        tool_names = {t.name for t in tools}
        assert {
            "inspect_project",
            "list_engines",
            "discover_routes",
            "create_test_plan",
            "run_suite",
            "run_test",
            "run_api_tests",
            "inspect_failure",
            "correlate_evidence",
            "cluster_failures",
            "get_run_summary",
            "get_quality_trends",
            "open_report",
        }.issubset(tool_names)

        resources = await server.list_resources()
        templates = await server.list_resource_templates()
        assert {"qamesh://config", "qamesh://engines", "qamesh://runs/latest"}.issubset(
            {str(r.uri) for r in resources}
        )
        assert "qamesh://runs/{run_id}" in {str(t.uri_template) for t in templates}

        prompts = await server.list_prompts()
        assert {
            "investigate-failure",
            "plan-regression-run",
            "release-readiness-summary",
        }.issubset({p.name for p in prompts})

        # Discovery & planning
        proj = _extract_structured(await server.call_tool("inspect_project", {}))
        assert proj["project_name"] == "mcp-demo"
        assert "super-secret-mcp-token" not in json.dumps(proj)
        assert "***REDACTED***" in json.dumps(proj)

        routes = _extract_structured(await server.call_tool("discover_routes", {}))
        assert any(r["route"] == "/api/health" for r in routes["routes"])

        plan = _extract_structured(
            await server.call_tool("create_test_plan", {"layers": ["web", "api"]})
        )
        assert {s["engine"] for s in plan["steps"]} == {"api", "playwright"}

        # Execute cross-layer Web + API suite
        suite_res = _extract_structured(
            await server.call_tool(
                "run_suite",
                {"engines": ["api", "playwright"], "suite_name": "mcp-e2e"},
            )
        )
        assert suite_res["status"] == "passed"
        assert suite_res["exit_code"] == 0
        assert suite_res["counts"]["total"] == 2
        run_id = suite_res["run_id"]
        trace_id = suite_res["trace_id"]

        # Correlate evidence across layers
        corr = _extract_structured(
            await server.call_tool("correlate_evidence", {"trace_id": trace_id})
        )
        assert sorted(corr["layers_present"]) == ["api", "web"]
        assert len(corr["traceparent_links"]) == 2

        # Execute failing API test via run_api_tests to verify inspect_failure & cluster_failures
        fail_api = _extract_structured(
            await server.call_tool(
                "run_api_tests",
                {
                    "base_url": local_test_server.base_url,
                    "requests": [
                        {
                            "name": "expect_missing_status",
                            "method": "GET",
                            "url": "/api/health",
                            "expected_status": 418,
                        }
                    ],
                },
            )
        )
        assert fail_api["status"] == "failed"
        assert fail_api["exit_code"] == 1
        fail_run_id = fail_api["run_id"]

        inspected = _extract_structured(
            await server.call_tool("inspect_failure", {"run_id": fail_run_id})
        )
        assert inspected["confirmed_facts"]["status"] == "failed"
        assert inspected["confirmed_facts"]["error_fingerprint"] is not None
        assert len(inspected["evidence_excerpts"]) == 1

        clustered = _extract_structured(
            await server.call_tool("cluster_failures", {"run_id": fail_run_id})
        )
        assert clustered["cluster_count"] == 1

        trends = _extract_structured(await server.call_tool("get_quality_trends", {"limit": 10}))
        assert trends["total_runs"] == 2

        # Execute targeted single test via run_test
        single_res = _extract_structured(
            await server.call_tool(
                "run_test",
                {"engine": "dummy", "test_filter": "pass"},
            )
        )
        assert single_res["status"] == "passed"

        # Open report inline and write inside workspace, while rejecting traversal outside
        report_res = _extract_structured(
            await server.call_tool(
                "open_report",
                {"run_id": run_id, "report_format": "markdown", "output_path": "mcp-report.md"},
            )
        )
        assert (tmp_path / "mcp-report.md").is_file()
        assert run_id in report_res["content"]

        with pytest.raises(ToolError):
            await server.call_tool(
                "open_report",
                {"run_id": run_id, "output_path": "../outside.md"},
            )

        # Read all 4 resources
        cfg_res = await server.read_resource("qamesh://config")
        assert "super-secret-mcp-token" not in str(cfg_res[0].content)
        engines_res = await server.read_resource("qamesh://engines")
        assert "playwright" in str(engines_res[0].content)
        latest_res = await server.read_resource("qamesh://runs/latest")
        assert single_res["run_id"] in str(latest_res[0].content)
        specific_res = await server.read_resource(f"qamesh://runs/{run_id}")
        assert trace_id in str(specific_res[0].content)

        # Render all 3 prompts
        p1 = await server.get_prompt("investigate-failure", {"run_id": fail_run_id})
        assert fail_run_id in p1.messages[0].content.text
        p2 = await server.get_prompt("plan-regression-run", {"goal": "checkout"})
        assert "discover_routes" in p2.messages[0].content.text
        p3 = await server.get_prompt("release-readiness-summary", {"run_id": run_id, "window": 5})
        assert "limit=5" in p3.messages[0].content.text

    anyio.run(_exercise)


@pytest.mark.integration
def test_mcp_read_only_profile_blocks_execution_and_writes(
    tmp_path: Path,
    local_test_server: Any,
) -> None:
    cfg_path = _write_workspace(tmp_path, local_test_server.base_url, profile="read_only")
    server = create_mcp_server(
        config_path=cfg_path,
        root_dir=tmp_path,
        permission_profile=PermissionProfile.READ_ONLY,
    )

    async def _exercise_read_only() -> None:
        # Read-only tools succeed
        proj = _extract_structured(await server.call_tool("inspect_project", {}))
        assert proj["permission_profile"] == "read_only"
        trends = _extract_structured(await server.call_tool("get_quality_trends", {}))
        assert trends["total_runs"] == 0

        # Execution tools are rejected cleanly
        for tool_name, args in [
            ("run_suite", {"engines": ["dummy"]}),
            ("run_test", {"engine": "dummy", "test_filter": "pass"}),
            ("run_api_tests", {"base_url": local_test_server.base_url}),
        ]:
            with pytest.raises(ToolError) as exc_info:
                await server.call_tool(tool_name, args)
            assert "read_only" in str(exc_info.value)

    anyio.run(_exercise_read_only)


@pytest.mark.integration
def test_mcp_stdio_transport_end_to_end(tmp_path: Path, local_test_server: Any) -> None:
    cfg_path = _write_workspace(tmp_path, local_test_server.base_url)

    async def _stdio_roundtrip() -> None:
        params = StdioServerParameters(
            command=sys.executable,
            args=[
                "-m",
                "qamesh",
                "mcp",
                "serve",
                "--transport",
                "stdio",
                "--config",
                str(cfg_path),
                "--root",
                str(tmp_path),
            ],
        )
        async with (
            stdio_client(params) as (read_stream, write_stream),
            ClientSession(read_stream, write_stream) as session,
        ):
            init_res = await session.initialize()
            assert init_res.server_info.name == "qamesh"

            tools_res = await session.list_tools()
            assert any(t.name == "run_suite" for t in tools_res.tools)

            run_res = await session.call_tool("run_suite", {"engines": ["dummy"]})
            assert not run_res.is_error
            payload = _extract_structured(run_res)
            assert payload["status"] == "passed"
            assert payload["counts"]["passed"] == 1

            latest = await session.read_resource("qamesh://runs/latest")  # type: ignore[arg-type]
            assert payload["run_id"] in str(latest.contents[0].text)  # type: ignore[union-attr]

    anyio.run(_stdio_roundtrip)


@pytest.mark.integration
def test_mcp_streamable_http_transport_end_to_end(
    tmp_path: Path,
    local_test_server: Any,
) -> None:
    import uvicorn

    cfg_path = _write_workspace(tmp_path, local_test_server.base_url)
    server = create_mcp_server(config_path=cfg_path, root_dir=tmp_path)

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = int(sock.getsockname()[1])

    starlette_app = server.streamable_http_app(host="127.0.0.1", streamable_http_path="/mcp")
    uv_config = uvicorn.Config(starlette_app, host="127.0.0.1", port=port, log_level="warning")
    uv_server = uvicorn.Server(uv_config)

    async def _http_roundtrip() -> None:
        serve_task = asyncio.create_task(uv_server.serve())
        try:
            for _ in range(100):
                if uv_server.started:
                    break
                await asyncio.sleep(0.05)
            assert uv_server.started, "MCP streamable-http server failed to start"

            url = f"http://127.0.0.1:{port}/mcp"
            async with (
                streamable_http_client(url) as (read_stream, write_stream),
                ClientSession(read_stream, write_stream) as session,
            ):
                init_res = await session.initialize()
                assert init_res.server_info.name == "qamesh"

                engines_res = await session.call_tool("list_engines", {})
                assert not engines_res.is_error
                engines_data = _extract_structured(engines_res)
                assert len(engines_data["engines"]) >= 3

                run_res = await session.call_tool("run_suite", {"engines": ["dummy"]})
                assert not run_res.is_error
                run_data = _extract_structured(run_res)
                assert run_data["status"] == "passed"
        finally:
            uv_server.should_exit = True
            await serve_task

    asyncio.run(_http_roundtrip())


@pytest.mark.integration
def test_mcp_cli_help_and_invalid_transport() -> None:
    help_res = cli_runner.invoke(app, ["mcp", "serve", "--help"])
    assert help_res.exit_code == 0
    assert "streamable-http" in help_res.stdout

    bad_res = cli_runner.invoke(app, ["mcp", "serve", "--transport", "invalid"])
    assert bad_res.exit_code == 2
