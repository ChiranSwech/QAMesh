"""End-to-end Phase 7 integration tests (Jira/Slack/Teams/GitHub notifiers, CLI, MCP)."""

from __future__ import annotations

import asyncio
import json
import threading
import urllib.parse
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from qamesh.cli.app import app
from qamesh.core.config import PermissionProfile, QAMeshConfig
from qamesh.core.execution import ExecutionRunner
from qamesh.core.plugins import build_default_registry
from qamesh.core.storage import SQLiteStore
from qamesh.mcp.server import create_mcp_server

cli_runner = CliRunner()


@dataclass
class MockEnterpriseServer:
    base_url: str
    slack_posts: list[dict[str, Any]] = field(default_factory=list)
    teams_posts: list[dict[str, Any]] = field(default_factory=list)
    jira_created: list[dict[str, Any]] = field(default_factory=list)
    jira_comments: list[dict[str, Any]] = field(default_factory=list)
    gh_comments: list[dict[str, Any]] = field(default_factory=list)
    gh_patches: list[dict[str, Any]] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)


@pytest.fixture()
def enterprise_mock_server() -> Iterator[MockEnterpriseServer]:
    """HTTP server implementing Slack, Teams, Jira REST v3, and GitHub PR APIs."""
    state = MockEnterpriseServer(base_url="")

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return None

        def _send_json(self, code: int, body: Any) -> None:
            raw = json.dumps(body).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_body(self) -> Any:
            length = int(self.headers.get("Content-Length", "0") or "0")
            text = self.rfile.read(length).decode("utf-8") if length > 0 else ""
            return json.loads(text) if text else None

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path == "/rest/api/3/search":
                qs = urllib.parse.parse_qs(parsed.query)
                jql = qs.get("jql", [""])[0]
                with state._lock:
                    matches = [
                        {"key": item["key"]}
                        for item in state.jira_created
                        if any(lbl in jql for lbl in item["labels"])
                    ]
                self._send_json(200, {"issues": matches})
                return

            if parsed.path == "/repos/acme/app/issues/7/comments":
                with state._lock:
                    self._send_json(200, list(state.gh_comments))
                return

            self._send_json(404, {"error": "not found"})

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            body = self._read_body()
            if parsed.path == "/webhooks/slack":
                with state._lock:
                    state.slack_posts.append(body)
                self._send_json(200, {"ok": True})
                return

            if parsed.path == "/webhooks/teams":
                with state._lock:
                    state.teams_posts.append(body)
                self._send_json(200, {"ok": 1})
                return

            if parsed.path == "/rest/api/3/issue":
                with state._lock:
                    key = f"QA-{100 + len(state.jira_created) + 1}"
                    state.jira_created.append(
                        {
                            "key": key,
                            "summary": body["fields"]["summary"],
                            "labels": body["fields"]["labels"],
                        }
                    )
                self._send_json(201, {"key": key})
                return

            if parsed.path.startswith("/rest/api/3/issue/") and parsed.path.endswith("/comment"):
                issue_key = parsed.path.split("/")[5]
                with state._lock:
                    state.jira_comments.append({"key": issue_key, "body": body})
                self._send_json(201, {"id": "c-1"})
                return

            if parsed.path == "/repos/acme/app/issues/7/comments":
                with state._lock:
                    cid = 100 + len(state.gh_comments) + 1
                    rec = {"id": cid, "body": body["body"]}
                    state.gh_comments.append(rec)
                self._send_json(201, rec)
                return

            self._send_json(404, {"error": "not found"})

        def do_PATCH(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            body = self._read_body()
            if parsed.path.startswith("/repos/acme/app/issues/comments/"):
                cid = int(parsed.path.rsplit("/", 1)[-1])
                with state._lock:
                    state.gh_patches.append({"id": cid, "body": body["body"]})
                    for item in state.gh_comments:
                        if item["id"] == cid:
                            item["body"] = body["body"]
                self._send_json(200, {"id": cid, "body": body["body"]})
                return
            self._send_json(404, {"error": "not found"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    state.base_url = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


@pytest.mark.integration
def test_enterprise_notifiers_dedup_jira_sticky_github_slack_teams_e2e(
    tmp_path: Path,
    enterprise_mock_server: MockEnterpriseServer,
) -> None:
    cfg = QAMeshConfig.model_validate(
        {
            "version": "1",
            "project_name": "enterprise-demo",
            "environment": "staging",
            "storage": {"sqlite_path": tmp_path / "qamesh.db"},
            "execution": {"artifacts_dir": tmp_path / "artifacts"},
            "notifiers": {
                "slack": {
                    "enabled": True,
                    "options": {
                        "webhook_url": f"{enterprise_mock_server.base_url}/webhooks/slack",
                        "notify_on": "always",
                    },
                },
                "teams": {
                    "enabled": True,
                    "options": {
                        "webhook_url": f"{enterprise_mock_server.base_url}/webhooks/teams",
                        "notify_on": "always",
                    },
                },
                "jira": {
                    "enabled": True,
                    "options": {
                        "base_url": enterprise_mock_server.base_url,
                        "project_key": "QA",
                        "email": "bot@example.com",
                        "api_token": "secret-jira-token",
                        "notify_on": "on_failure",
                        "deduplicate_by_fingerprint": True,
                    },
                },
                "github": {
                    "enabled": True,
                    "options": {
                        "api_base_url": enterprise_mock_server.base_url,
                        "repository": "acme/app",
                        "pr_number": 7,
                        "token": "ghp-secret-token",
                        "notify_on": "always",
                    },
                },
            },
        }
    )

    registry = build_default_registry(load_entrypoints=True)
    store = SQLiteStore(cfg.storage.sqlite_path)
    runner = ExecutionRunner(config=cfg, registry=registry, store=store)
    try:
        # Run 1 (fails) -> creates Jira bug #1, creates GitHub PR comment #1, posts Slack & Teams
        run1, _ = runner.run(
            engines=["dummy"],
            engine_options_override={"dummy": {"scenario": "fail"}},
        )
        # Run 2 (same fingerprint) -> comments on Jira bug and PATCHes sticky PR comment
        run2, _ = runner.run(
            engines=["dummy"],
            engine_options_override={"dummy": {"scenario": "fail"}},
        )

        assert len(enterprise_mock_server.slack_posts) == 2
        assert len(enterprise_mock_server.teams_posts) == 2
        assert len(enterprise_mock_server.jira_created) == 1
        assert len(enterprise_mock_server.jira_comments) == 1
        assert enterprise_mock_server.jira_comments[0]["key"] == "QA-101"
        assert len(enterprise_mock_server.gh_comments) == 1
        assert len(enterprise_mock_server.gh_patches) == 1
        assert run2.run_id in enterprise_mock_server.gh_patches[0]["body"]
        assert run1.run_id not in enterprise_mock_server.gh_patches[0]["body"]
    finally:
        store.close()


@pytest.mark.integration
def test_phase7_cli_notifiers_flakes_risk_scaffold_and_mcp(tmp_path: Path) -> None:
    cfg_path = tmp_path / "qamesh.yaml"
    db_path = tmp_path / "data" / "qamesh.db"
    artifacts_dir = tmp_path / "artifacts"
    cfg_path.write_text(
        f"""
version: "1"
project_name: phase7-cli-mcp
environment: test
storage:
  sqlite_path: "{db_path.as_posix()}"
execution:
  artifacts_dir: "{artifacts_dir.as_posix()}"
engines:
  dummy:
    enabled: true
    options:
      scenario: mixed
""",
        encoding="utf-8",
    )

    # Seed two runs: run pass + run fail to create chronological status transitions
    r_pass = cli_runner.invoke(
        app,
        [
            "run",
            "--engine",
            "dummy",
            "--option",
            "dummy.scenario=pass",
            "--config",
            str(cfg_path),
            "--json",
        ],
    )
    assert r_pass.exit_code == 0
    r_fail = cli_runner.invoke(
        app,
        [
            "run",
            "--engine",
            "dummy",
            "--option",
            "dummy.scenario=mixed",
            "--config",
            str(cfg_path),
            "--json",
        ],
    )
    assert r_fail.exit_code == 1

    notifiers_res = cli_runner.invoke(app, ["notifiers", "list", "--json"])
    assert notifiers_res.exit_code == 0
    notifier_names = {n["name"] for n in json.loads(notifiers_res.stdout)}
    assert {"slack", "teams", "jira", "github"}.issubset(notifier_names)

    flakes_res = cli_runner.invoke(app, ["runs", "flakes", "--config", str(cfg_path), "--json"])
    assert flakes_res.exit_code == 0
    flakes_data = json.loads(flakes_res.stdout)
    assert flakes_data["runs_analyzed"] == 2
    assert flakes_data["insights"]

    risk_res = cli_runner.invoke(
        app,
        [
            "plan",
            "risk",
            "--changed",
            "src/qamesh/core/runner.py",
            "--config",
            str(cfg_path),
            "--json",
        ],
    )
    assert risk_res.exit_code == 0
    risk_data = json.loads(risk_res.stdout)
    assert risk_data["selected_count"] >= 1

    scaffold_res = cli_runner.invoke(
        app,
        [
            "plugin",
            "scaffold",
            "my_custom_probe",
            "--kind",
            "engine",
            "--out",
            str(tmp_path),
            "--json",
        ],
    )
    assert scaffold_res.exit_code == 0
    scaffold_json = json.loads(scaffold_res.stdout)
    assert (Path(scaffold_json["project_root"]) / "pyproject.toml").is_file()

    # Verify MCP Phase 7 tools & resource
    server = create_mcp_server(
        config_path=cfg_path,
        root_dir=tmp_path,
        permission_profile=PermissionProfile.READ_ONLY,
    )

    def _extract_structured(result: Any) -> dict[str, Any]:
        if getattr(result, "structured_content", None) is not None:
            return dict(result.structured_content)
        if getattr(result, "structuredContent", None) is not None:
            return dict(result.structuredContent)
        return dict(json.loads(result.content[0].text))

    async def _run_mcp() -> None:
        tools = {t.name for t in await server.list_tools()}
        assert {"analyze_flakiness", "select_risk_tests", "list_notifiers"}.issubset(tools)
        resources = {str(r.uri) for r in await server.list_resources()}
        assert "qamesh://flakiness" in resources

        fl = _extract_structured(await server.call_tool("analyze_flakiness", {}))
        assert fl["runs_analyzed"] == 2
        sel = _extract_structured(
            await server.call_tool("select_risk_tests", {"changed_files": ["src/core/runner.py"]})
        )
        assert sel["selected_count"] >= 1
        ntf = _extract_structured(await server.call_tool("list_notifiers", {}))
        assert {"slack", "teams", "jira", "github"}.issubset(
            {item["name"] for item in ntf["notifiers"]}
        )
        res_fl = await server.read_resource("qamesh://flakiness")
        assert "runs_analyzed" in str(res_fl[0].content)

    asyncio.run(_run_mcp())
