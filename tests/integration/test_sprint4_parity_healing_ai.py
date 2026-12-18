"""Sprint 4 tests: Dashboard parity & wheel assets, healing approval UX, and opt-in AI."""

from __future__ import annotations

import json
import re
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from qamesh.cli.app import app
from qamesh.core.config import (
    ExecutionConfig,
    MCPConfig,
    PermissionProfile,
    ProviderInstanceConfig,
    QAMeshConfig,
    StorageConfig,
    redact_secrets,
)
from qamesh.core.contracts.ai import (
    LLMCompletionRequest,
    LLMCompletionResponse,
    ProviderMetadata,
    VisionAnalysisRequest,
    VisionAnalysisResponse,
    VisionFinding,
)
from qamesh.core.events import EventStatus, RunStatus
from qamesh.core.execution import ExecutionRunner
from qamesh.core.plugins import PluginRegistry, hookimpl
from qamesh.core.reporting import build_run_report, format_run_report_html
from qamesh.core.storage import SQLiteStore
from qamesh.dashboard import (
    create_dashboard_server,
    export_static_bundle,
    resolve_dashboard_assets_dir,
)
from qamesh.engines.api import ApiEnginePlugin
from qamesh.engines.evals import EvalsEnginePlugin
from qamesh.engines.explore import (
    CapturedExplorationStep,
    DOMCandidate,
    ExplorationEnginePlugin,
    ExplorationTrace,
    PersonaSpec,
)
from qamesh.engines.explore.explorer import _select_fill_value
from qamesh.engines.playwright import PlaywrightEnginePlugin
from qamesh.mcp.server import create_mcp_server
from qamesh.mcp.service import QAMeshMCPService

cli_runner = CliRunner()


def _make_html_server(routes: dict[str, str]) -> tuple[ThreadingHTTPServer, str, threading.Thread]:
    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            if path == "/api/ok":
                body = json.dumps({"status": "ok"}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            html = routes.get(path, routes.get("/", "<html><body>Not Found</body></html>"))
            payload = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format: str, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}", thread


@pytest.mark.integration
def test_dashboard_static_assets_bundled_and_ui_parity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from playwright.sync_api import sync_playwright

    assets_dir = resolve_dashboard_assets_dir()
    assert assets_dir is not None
    assert (assets_dir / "index.html").is_file()
    assert assets_dir.name == "static"

    html = """
    <!doctype html>
    <html>
      <body>
        <main>
          <h1 id="title">Dashboard Parity Fixture</h1>
          <button id="go-btn" data-testid="go">Go</button>
          <div id="out">ready</div>
        </main>
      </body>
    </html>
    """
    server, base_url, thread = _make_html_server({"/": html})
    try:
        db_path = tmp_path / "data" / "qamesh.db"
        artifacts_dir = tmp_path / "artifacts"
        registry = PluginRegistry()
        registry.register_plugin(ApiEnginePlugin(), name="api")
        registry.register_plugin(PlaywrightEnginePlugin(), name="playwright")
        store = SQLiteStore(db_path)
        cfg = QAMeshConfig(
            project_name="sprint4-parity",
            environment="test",
            storage=StorageConfig(sqlite_path=db_path),
            execution=ExecutionConfig(artifacts_dir=artifacts_dir),
        )
        runner = ExecutionRunner(config=cfg, registry=registry, store=store)

        # Baseline run: API + Playwright both passing
        run_a, _ = runner.run(
            engines=["api", "playwright"],
            suite_name="parity-suite",
            engine_options_override={
                "api": {
                    "mode": "httpx",
                    "base_url": base_url,
                    "requests": [{"name": "ok_check", "method": "GET", "url": "/api/ok"}],
                },
                "playwright": {
                    "mode": "native",
                    "headless": True,
                    "base_url": base_url,
                    "capture_screenshot": "always",
                    "scenarios": [
                        {
                            "name": "home_check",
                            "actions": [
                                {"action": "goto", "url": "/"},
                                {"action": "assert_text", "selector": "#title", "text": "Parity"},
                            ],
                        }
                    ],
                },
            },
        )
        # Candidate run: ok_check regresses from passed -> failed
        run_b, events_b = runner.run(
            engines=["api", "playwright"],
            suite_name="parity-suite",
            engine_options_override={
                "api": {
                    "mode": "httpx",
                    "base_url": base_url,
                    "requests": [
                        {
                            "name": "ok_check",
                            "method": "GET",
                            "url": "/api/ok",
                            "expected_status": 418,
                        }
                    ],
                },
                "playwright": {
                    "mode": "native",
                    "headless": True,
                    "base_url": base_url,
                    "capture_screenshot": "always",
                    "scenarios": [
                        {
                            "name": "home_check",
                            "actions": [
                                {"action": "goto", "url": "/"},
                                {"action": "assert_text", "selector": "#title", "text": "Parity"},
                            ],
                        }
                    ],
                },
            },
        )

        # Verify standalone HTML formatting works and carries clean domain structure
        rep_b = build_run_report(run_b, events_b)
        html_str = format_run_report_html(
            rep_b,
            events=events_b,
            artifacts_dir=artifacts_dir,
            root_dir=tmp_path,
        )
        assert "<!doctype html>" in html_str.lower()

        # Verify isolated cwd static export still finds packaged assets in wheel install layout
        iso_cwd = tmp_path / "isolated_cwd"
        iso_cwd.mkdir()
        bundle_out = tmp_path / "static_bundle_out"
        monkeypatch.chdir(iso_cwd)
        export_summary = export_static_bundle(
            cfg,
            store,
            registry,
            output_dir=bundle_out,
            root_dir=tmp_path,
        )
        assert export_summary["assets_bundled"] is True
        assert (bundle_out / "index.html").is_file()
        assert (bundle_out / "report.html").is_file()

        dash_srv = create_dashboard_server(
            cfg,
            host="127.0.0.1",
            port=0,
            root_dir=tmp_path,
            registry=registry,
        )
        dash_url = dash_srv.url
        dash_thread = threading.Thread(target=dash_srv.serve_forever, daemon=True)
        dash_thread.start()
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch(headless=True)
                page = browser.new_page(viewport={"width": 1280, "height": 840})
                page_errors: list[str] = []
                page.on("pageerror", lambda e: page_errors.append(str(e)))
                page.goto(dash_url, wait_until="networkidle")

                # Open Run Compare view and select Baseline A vs Candidate B
                compare_btn = page.get_by_role("button", name=re.compile(r"compare", re.I)).first
                compare_btn.click()
                selects = page.locator("select")
                selects.nth(1).wait_for(state="visible", timeout=5000)
                assert selects.count() >= 2
                selects.nth(0).select_option(run_a.run_id)
                selects.nth(1).select_option(run_b.run_id)
                page.get_by_text("ok_check").first.wait_for(state="visible", timeout=5000)
                body_text = page.locator("body").inner_text()
                assert "Regression" in body_text or "regression" in body_text.lower()
                assert "ok_check" in body_text

                # Open Run B -> Domain Insights -> inspect HTTP cURL & Lightbox
                runs_btn = page.get_by_role("button", name=re.compile(r"runs|overview", re.I)).first
                runs_btn.click()
                run_b_btn = page.locator(f"button:has-text('{run_b.run_id}')").first
                run_b_btn.wait_for(state="visible", timeout=5000)
                run_b_btn.click()
                insights_btn = page.get_by_role("button", name=re.compile(r"insights", re.I)).first
                insights_btn.wait_for(state="visible", timeout=5000)
                insights_btn.click()
                page.get_by_text("HTTP & API Exchanges").first.wait_for(
                    state="visible", timeout=5000
                )
                insights_text = page.locator("body").inner_text()
                assert "HTTP & API Exchanges" in insights_text

                curl_toggle = page.get_by_role("button", name="cURL", exact=True).first
                curl_toggle.click()
                page.get_by_text(re.compile(r"curl -X")).first.wait_for(
                    state="visible", timeout=5000
                )
                assert "curl -X" in page.locator("body").inner_text()

                shot_btn = page.locator(".shot-preview-btn").first
                shot_btn.click()
                page.wait_for_selector(".lightbox-backdrop", timeout=3000)
                page.keyboard.press("Escape")
                page.wait_for_timeout(150)
                assert page.locator(".lightbox-backdrop").count() == 0
                assert not page_errors

                browser.close()
        finally:
            dash_srv.shutdown()
            dash_srv.close()
            dash_thread.join(timeout=2)
            store.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.integration
def test_explore_strategy_goal_multistep_healing_and_approval_flow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page_v1 = """
    <!doctype html>
    <html>
      <body>
        <a id="about-link" href="/about">About Company</a>
        <input id="search-box" name="query" type="text" placeholder="Search" />
        <input id="email-box" name="email" type="email" placeholder="Work Email" />
        <button id="pricing-btn" onclick="document.getElementById('status').textContent='pricing'">
          Pricing Plan
        </button>
        <button id="submit-btn" type="submit"
                onclick="document.getElementById('status').textContent='submitted'">
          Submit Form
        </button>
        <div id="status">idle</div>
      </body>
    </html>
    """
    page_v2 = """
    <!doctype html>
    <html>
      <body>
        <input data-testid="email-v2" name="email" type="email" placeholder="Work Email" />
        <button data-testid="submit-v2"
                onclick="document.getElementById('status').textContent='submitted-v2'">
          Submit Form
        </button>
        <div id="status">idle</div>
      </body>
    </html>
    """
    server, base_url, thread = _make_html_server(
        {"/v1": page_v1, "/v2": page_v2, "/about": "<html><body>About</body></html>"}
    )
    try:
        cfg_path = tmp_path / "qamesh.yaml"
        db_path = tmp_path / "data" / "qamesh.db"
        artifacts_dir = tmp_path / "artifacts"
        cfg_path.write_text(
            f"""
version: "1"
project_name: sprint4-healing
environment: test
storage:
  sqlite_path: "{db_path.as_posix()}"
execution:
  artifacts_dir: "{artifacts_dir.as_posix()}"
""",
            encoding="utf-8",
        )
        cfg = QAMeshConfig(
            project_name="sprint4-healing",
            environment="test",
            storage=StorageConfig(sqlite_path=db_path),
            execution=ExecutionConfig(artifacts_dir=artifacts_dir),
        )
        registry = PluginRegistry()
        registry.register_plugin(ExplorationEnginePlugin(), name="explore")
        store = SQLiteStore(db_path)
        runner = ExecutionRunner(config=cfg, registry=registry, store=store)

        # 1. Verify form_fuzz boundary fuzzing vs goal-guided interactive_priority
        _, fuzz_events = runner.run(
            engines=["explore"],
            suite_name="strategy-test",
            engine_options_override={
                "explore": {
                    "mode": "web_explore",
                    "base_url": base_url,
                    "start_urls": ["/v1"],
                    "capture_screenshots": False,
                    "run_visual_qa": False,
                    "personas": [
                        PersonaSpec(
                            name="fuzz_bot",
                            strategy="form_fuzz",
                            max_steps=3,
                        ).model_dump(),
                        PersonaSpec(
                            name="pricing_scout",
                            strategy="interactive_priority",
                            goal="Open Pricing Plan details",
                            max_steps=1,
                        ).model_dump(),
                    ],
                }
            },
        )
        assert len(fuzz_events) == 2
        fuzz_trace_path = Path(fuzz_events[0].evidence[0].path)
        fuzz_trace = ExplorationTrace.model_validate_json(
            fuzz_trace_path.read_text(encoding="utf-8")
        )
        assert fuzz_trace.summary.get("execution_mode") == "deterministic_dom"
        assert fuzz_trace.summary.get("strategy") == "form_fuzz"
        email_step = next(s for s in fuzz_trace.steps if "email" in s.selector)
        assert "fuzz+test'" in (email_step.value or "")
        assert (
            _select_fill_value(
                DOMCandidate(selector='input[type="number"]', tag="input", input_type="number"),
                PersonaSpec(name="f", strategy="form_fuzz"),
                1,
            )
            == "-999999"
        )

        goal_trace_path = Path(fuzz_events[1].evidence[0].path)
        goal_trace = ExplorationTrace.model_validate_json(
            goal_trace_path.read_text(encoding="utf-8")
        )
        assert goal_trace.steps[0].selector == "#pricing-btn"

        # 2. Multi-step replay with continue_on_error=True collecting 2 independent proposals
        broken_trace = ExplorationTrace(
            exploration_id="multi_break_01",
            target_url=f"{base_url}/v2",
            persona="author",
            steps=[
                CapturedExplorationStep(
                    step_index=1,
                    persona="author",
                    url_before=f"{base_url}/v2",
                    url_after=f"{base_url}/v2",
                    action="fill",
                    selector="#legacy-email-box",
                    fallback_selectors=['input[name="email"]'],
                    value="qa@example.com",
                    element_tag="input",
                ),
                CapturedExplorationStep(
                    step_index=2,
                    persona="author",
                    url_before=f"{base_url}/v2",
                    url_after=f"{base_url}/v2",
                    action="click",
                    selector="#legacy-submit-btn",
                    fallback_selectors=['button:has-text("Submit Form")'],
                    element_text="Submit Form",
                    element_tag="button",
                ),
            ],
        )
        broken_trace_path = tmp_path / "broken-multi-trace.json"
        broken_trace_path.write_text(broken_trace.model_dump_json(indent=2), encoding="utf-8")

        tests_dir = tmp_path / "tests"
        tests_dir.mkdir()
        generated_test = tests_dir / "test_checkout_flow.py"
        generated_test.write_text(
            "def test_flow(page):\n"
            "    page.locator('#legacy-email-box').fill('qa@example.com')\n"
            "    page.locator('#legacy-submit-btn').click()\n",
            encoding="utf-8",
        )

        replay_run, replay_events = runner.run(
            engines=["explore"],
            suite_name="replay-multi",
            engine_options_override={
                "explore": {
                    "mode": "replay",
                    "replay_trace_path": str(broken_trace_path),
                    "continue_on_error": True,
                    "capture_screenshots": False,
                    "run_visual_qa": False,
                }
            },
        )
        assert replay_run.status == RunStatus.FAILED
        assert len(replay_events) == 1
        rev = replay_events[0]
        assert rev.status == EventStatus.FAILED
        assert len(rev.metadata["failed_steps"]) == 2
        proposals = rev.metadata["healing_proposals"]
        assert len(proposals) == 2
        proposals_path = Path(str(rev.metadata["healing_proposals_path"]))
        assert proposals_path.is_file()

        # 3. Governance checks via MCP service
        exec_cfg_path = tmp_path / "qamesh-exec.yaml"
        exec_cfg_path.write_text(
            cfg_path.read_text(encoding="utf-8") + "mcp:\n  permission_profile: execute\n",
            encoding="utf-8",
        )
        with pytest.raises(Exception, match="author"):
            QAMeshMCPService(root_dir=tmp_path, config_path=exec_cfg_path).approve_healing_proposal(
                proposal_path=str(proposals_path),
                proposal_id=proposals[0]["proposal_id"],
                approved=True,
            )

        author_cfg_path = tmp_path / "qamesh-author.yaml"
        author_cfg_path.write_text(
            cfg_path.read_text(encoding="utf-8") + "mcp:\n  permission_profile: author\n",
            encoding="utf-8",
        )
        author_svc = QAMeshMCPService(root_dir=tmp_path, config_path=author_cfg_path)
        with pytest.raises(Exception, match="Trusted human authorization"):
            author_svc.approve_healing_proposal(
                proposal_path=str(proposals_path),
                proposal_id=proposals[0]["proposal_id"],
                approved=True,
            )
        monkeypatch.setenv("QAMESH_APPROVAL_TOKEN", "sprint4-healing-secret")
        monkeypatch.setenv("QAMESH_APPROVER", "qa.lead@ci")
        with pytest.raises(ValueError, match="outside"):
            author_svc.approve_healing_proposal(
                proposal_path=str(proposals_path),
                proposal_id=proposals[0]["proposal_id"],
                target_file="../outside.py",
                apply_patch=True,
                approval_token="sprint4-healing-secret",
            )

        # Reject proposal 2 via MCP -> leaves test file and historical SQLite untouched
        reject_res = author_svc.approve_healing_proposal(
            proposal_path=str(proposals_path),
            proposal_id=proposals[1]["proposal_id"],
            decision="rejected",
        )
        assert reject_res["status"] == "rejected"
        assert "#legacy-submit-btn" in generated_test.read_text(encoding="utf-8")

        # Verify FastMCP exposes approve_healing_proposal tool cleanly
        mcp_srv = create_mcp_server(root_dir=tmp_path, config_path=author_cfg_path)
        assert "approve_healing_proposal" in {
            tool.name for tool in mcp_srv._tool_manager.list_tools()
        }

        # 4. Two-step approve then apply proposal 1 via CLI `qamesh explore approve`
        cli_approve = cli_runner.invoke(
            app,
            [
                "explore",
                "approve",
                str(proposals_path),
                "--proposal-id",
                proposals[0]["proposal_id"],
                "--approval-token",
                "sprint4-healing-secret",
                "--root",
                str(tmp_path),
                "--json",
            ],
        )
        assert cli_approve.exit_code == 0, cli_approve.output
        assert json.loads(cli_approve.stdout)["status"] == "approved"

        cli_res = cli_runner.invoke(
            app,
            [
                "explore",
                "approve",
                str(proposals_path),
                "--proposal-id",
                proposals[0]["proposal_id"],
                "--target-file",
                "tests/test_checkout_flow.py",
                "--apply",
                "--approval-token",
                "sprint4-healing-secret",
                "--root",
                str(tmp_path),
                "--json",
            ],
        )
        assert cli_res.exit_code == 0, cli_res.output
        parsed_cli = json.loads(cli_res.stdout)
        assert parsed_cli["status"] == "applied"
        assert parsed_cli["applied"] is True
        assert parsed_cli["approved_by"] == "qa.lead@ci"
        assert Path(str(parsed_cli["original_backup_path"])).is_file()
        assert parsed_cli["original_failure_preserved"] is True
        assert parsed_cli["historical_runs_mutated"] is False

        patched_content = generated_test.read_text(encoding="utf-8")
        assert "#legacy-email-box" not in patched_content
        assert proposals[0]["proposed_selector"] in patched_content

        # Historical SQLite records remain FAILED (never rewritten)
        persisted_run = store.get_run(replay_run.run_id)
        persisted_events = store.list_events(replay_run.run_id)
        assert persisted_run is not None
        assert persisted_run.status == RunStatus.FAILED
        assert persisted_events[0].status == EventStatus.FAILED
        store.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.integration
def test_opt_in_ai_and_vision_providers_and_secret_redaction(tmp_path: Path) -> None:
    html = """
    <!doctype html>
    <html>
      <body>
        <button id="alpha-btn">Alpha</button>
        <button id="beta-checkout">Checkout Now</button>
      </body>
    </html>
    """
    server, base_url, thread = _make_html_server({"/": html})

    class FakeLLMProvider:
        def __init__(self) -> None:
            self.calls = 0

        @property
        def metadata(self) -> ProviderMetadata:
            return ProviderMetadata(
                name="fake_llm",
                version="1.0.0",
                provider_type="llm",
                description="Test LLM provider",
                capabilities=frozenset({"complete"}),
            )

        def validate_config(self, config: dict[str, Any]) -> None:
            return None

        def complete(
            self,
            request: LLMCompletionRequest,
            *,
            config: dict[str, Any] | None = None,
        ) -> LLMCompletionResponse:
            self.calls += 1
            if request.json_mode and "Available actions:" in request.prompt:
                # Choose index 1 if available (beta-checkout)
                payload = json.dumps({"index": 1})
            elif request.json_mode:
                payload = json.dumps(
                    {"score": 0.92, "passed": True, "reason": "Grounded via FakeLLMProvider"}
                )
            else:
                payload = "Generated answer from FakeLLM"
            return LLMCompletionResponse(
                text=payload,
                provider_name="fake_llm",
                model=str((config or {}).get("model") or "fake-gpt-1"),
                latency_ms=12.5,
                cost_usd=0.0002,
            )

    class FakeVisionProvider:
        def __init__(self) -> None:
            self.calls = 0

        @property
        def metadata(self) -> ProviderMetadata:
            return ProviderMetadata(
                name="fake_vision",
                version="1.0.0",
                provider_type="vision",
                description="Test Vision analyzer",
                capabilities=frozenset({"analyze_screenshot"}),
            )

        def validate_config(self, config: dict[str, Any]) -> None:
            return None

        def analyze_screenshot(
            self,
            request: VisionAnalysisRequest,
            *,
            config: dict[str, Any] | None = None,
        ) -> VisionAnalysisResponse:
            self.calls += 1
            return VisionAnalysisResponse(
                summary="Detected low-contrast CTA badge",
                issues=[
                    VisionFinding(
                        check="vision_contrast",
                        severity="moderate",
                        element="#beta-checkout",
                        message="FakeVLM spotted muted contrast on checkout button",
                        confidence=0.87,
                    )
                ],
                provider_name="fake_vision",
                model=str((config or {}).get("model") or "fake-vlm-1"),
            )

    fake_llm = FakeLLMProvider()
    fake_vision = FakeVisionProvider()

    class FakeProviderPlugin:
        @hookimpl
        def qamesh_register_providers(self) -> list[Any]:
            return [fake_llm, fake_vision]

    try:
        db_path = tmp_path / "data" / "qamesh.db"
        artifacts_dir = tmp_path / "artifacts"
        store = SQLiteStore(db_path)
        registry = PluginRegistry()
        registry.register_plugin(EvalsEnginePlugin(), name="evals")
        registry.register_plugin(ExplorationEnginePlugin(), name="explore")
        registry.register_plugin(FakeProviderPlugin(), name="fake_ai")

        # 1. Providers disabled by default: zero outbound calls + secret redaction check
        cfg_disabled = QAMeshConfig(
            project_name="sprint4-ai-off",
            environment="test",
            storage=StorageConfig(sqlite_path=db_path),
            execution=ExecutionConfig(artifacts_dir=artifacts_dir),
            mcp=MCPConfig(permission_profile=PermissionProfile.EXECUTE),
            providers={
                "fake_llm": ProviderInstanceConfig(
                    enabled=False,
                    model="fake-gpt-1",
                    options={"api_key": "sk-secret-provider-token-999"},
                ),
                "fake_vision": ProviderInstanceConfig(
                    enabled=False,
                    model="fake-vlm-1",
                    options={"token": "vlm-secret-123"},
                ),
            },
        )
        redacted_dump = redact_secrets(cfg_disabled.model_dump(mode="json"))
        assert redacted_dump["providers"]["fake_llm"]["options"]["api_key"] == "***REDACTED***"
        assert redacted_dump["providers"]["fake_vision"]["options"]["token"] == "***REDACTED***"

        runner_off = ExecutionRunner(config=cfg_disabled, registry=registry, store=store)
        run_det, eval_det_events = runner_off.run(
            engines=["evals"],
            suite_name="det-eval",
            engine_options_override={
                "evals": {
                    "mode": "deterministic",
                    "cases": [
                        {
                            "name": "det_case",
                            "prompt": "2+2?",
                            "actual_output": "4",
                            "expected_output": "4",
                        }
                    ],
                }
            },
        )
        assert run_det.status == RunStatus.PASSED
        assert eval_det_events[0].metadata["evaluation_mode"] == "deterministic"
        assert fake_llm.calls == 0

        # Explicit request for mode="llm_provider" while disabled MUST fail loudly
        err_run, err_events = runner_off.run(
            engines=["evals"],
            suite_name="llm-missing",
            engine_options_override={
                "evals": {
                    "mode": "llm_provider",
                    "cases": [{"name": "c1", "prompt": "hi", "actual_output": "hello"}],
                }
            },
        )
        assert err_run.status == RunStatus.ERROR
        assert err_events[0].error is not None
        assert "ModelProviderAdapter" in err_events[0].error.message
        assert fake_llm.calls == 0

        # 2. Explicitly enable both providers and opt into LLM Evals + Vision/LLM Explore
        cfg_enabled = cfg_disabled.model_copy(
            update={
                "providers": {
                    "fake_llm": ProviderInstanceConfig(enabled=True, model="fake-gpt-1"),
                    "fake_vision": ProviderInstanceConfig(enabled=True, model="fake-vlm-1"),
                }
            }
        )
        runner_on = ExecutionRunner(config=cfg_enabled, registry=registry, store=store)
        run_llm_eval, llm_eval_events = runner_on.run(
            engines=["evals"],
            suite_name="llm-eval",
            engine_options_override={
                "evals": {
                    "mode": "llm_provider",
                    "ai_provider": "fake_llm",
                    "cases": [
                        {
                            "name": "rag_answer_check",
                            "prompt": "What is QAMesh?",
                            "expected_output": "Hybrid QA engine",
                        }
                    ],
                }
            },
        )
        assert run_llm_eval.status == RunStatus.PASSED
        assert fake_llm.calls == 2  # generation + judge
        assert llm_eval_events[0].metadata["evaluation_mode"] == "llm_provider"
        eval_json = json.loads(
            Path(llm_eval_events[0].evidence[0].path).read_text(encoding="utf-8")
        )
        assert eval_json["evaluation_mode"] == "llm_provider"

        run_ai_explore, ai_explore_events = runner_on.run(
            engines=["explore"],
            suite_name="ai-explore",
            engine_options_override={
                "explore": {
                    "mode": "web_explore",
                    "base_url": base_url,
                    "start_urls": ["/"],
                    "ai_goal_planning": True,
                    "ai_provider": "fake_llm",
                    "use_vision_qa": True,
                    "vision_provider": "fake_vision",
                    "run_visual_qa": True,
                    "capture_screenshots": False,
                    "personas": [
                        PersonaSpec(
                            name="vlm_explorer",
                            goal="Inspect controls",
                            max_steps=1,
                        ).model_dump()
                    ],
                }
            },
        )
        assert run_ai_explore.status == RunStatus.PASSED
        assert fake_llm.calls == 3
        assert fake_vision.calls == 2  # initial screenshot + step 1 screenshot
        aev = ai_explore_events[0]
        assert aev.metadata["execution_mode"] == "vision_and_llm_assisted"
        trace_ref = next(ref for ref in aev.evidence if ref.path.endswith("exploration-trace.json"))
        trace_data = json.loads(Path(trace_ref.path).read_text(encoding="utf-8"))
        assert trace_data["summary"]["execution_mode"] == "vision_and_llm_assisted"
        assert trace_data["steps"][0]["selector"] == "#beta-checkout"
        assert any(
            issue.get("source") == "vision:fake_vision"
            for issue in trace_data["steps"][0]["visual_issues"]
        )

        # Verify `qamesh doctor --json` executes cleanly
        cfg_file = tmp_path / "doctor.yaml"
        cfg_file.write_text(
            f"""
version: "1"
project_name: doc-test
environment: test
storage:
  sqlite_path: "{db_path.as_posix()}"
execution:
  artifacts_dir: "{artifacts_dir.as_posix()}"
""",
            encoding="utf-8",
        )
        doc_res = cli_runner.invoke(app, ["doctor", "--config", str(cfg_file), "--json"])
        assert doc_res.exit_code == 0, doc_res.output
        doc_json = json.loads(doc_res.stdout)
        assert "registered_providers" in doc_json
        store.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
