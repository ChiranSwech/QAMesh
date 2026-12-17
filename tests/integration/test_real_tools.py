"""Non-stubbed real-tool integration suite executed cleanly offline in the CI real-tools lane."""

from __future__ import annotations

import json
import os
import shutil
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from qamesh.core.config import ExecutionConfig, QAMeshConfig, StorageConfig
from qamesh.core.events import EventStatus, RunStatus
from qamesh.core.execution import ExecutionRunner
from qamesh.core.plugins import PluginRegistry
from qamesh.core.storage import SQLiteStore
from qamesh.engines.accessibility import AccessibilityEnginePlugin
from qamesh.engines.accessibility.scanner import resolve_axe_script_path
from qamesh.engines.evals import EvalsEnginePlugin
from qamesh.engines.k6 import K6EnginePlugin
from qamesh.engines.playwright import PlaywrightEnginePlugin


def _make_runner(tmp_path: Path, plugin: Any, name: str) -> tuple[ExecutionRunner, SQLiteStore]:
    cfg = QAMeshConfig(
        project_name="real-tools-e2e",
        environment="ci",
        storage=StorageConfig(sqlite_path=tmp_path / "real.db"),
        execution=ExecutionConfig(artifacts_dir=tmp_path / "artifacts"),
    )
    registry = PluginRegistry()
    registry.register_plugin(plugin, name=name)
    store = SQLiteStore(cfg.storage.sqlite_path)
    return ExecutionRunner(config=cfg, registry=registry, store=store), store


def _find_node_modules_with_pkg(package_name: str) -> Path | None:
    rel_pkg = Path(*package_name.split("/"))
    candidates: list[Path] = [Path.cwd() / "node_modules"]
    if env_node_path := os.environ.get("NODE_PATH"):
        candidates.extend(Path(p) for p in env_node_path.split(os.pathsep) if p.strip())
    for base in candidates:
        if (base / rel_pkg).is_dir():
            return base.resolve()
    return None


@pytest.mark.real_tools
def test_real_k6_load_execution(tmp_path: Path, local_test_server: Any) -> None:
    if shutil.which("k6") is None:
        pytest.skip("k6 binary not installed on PATH")

    runner, store = _make_runner(tmp_path, K6EnginePlugin(), "k6")
    try:
        run, events = runner.run(
            engines=["k6"],
            timeout_seconds=30.0,
            engine_options_override={
                "k6": {
                    "base_url": local_test_server.base_url,
                    "capture_timeseries": True,
                    "profiles": [
                        {
                            "name": "real_k6_smoke",
                            "target_url": "/api/health",
                            "vus": 2,
                            "duration": "1s",
                        }
                    ],
                }
            },
        )
        assert run.status == RunStatus.PASSED
        assert len(events) == 1
        ev = events[0]
        assert ev.status == EventStatus.PASSED
        assert ev.metrics["http_reqs_count"] >= 1.0
        assert ev.metrics["http_req_duration_p95"] >= 0.0
        health_reqs = local_test_server.requests_for("/api/health")
        assert any(
            r.headers.get("traceparent", "").startswith(f"00-{run.trace_id}-") for r in health_reqs
        )
    finally:
        store.close()


@pytest.mark.real_tools
def test_real_playwright_ts_bridge_execution(tmp_path: Path, local_test_server: Any) -> None:
    if shutil.which("npx") is None:
        pytest.skip("npx not installed on PATH")
    node_modules = _find_node_modules_with_pkg("@playwright/test")
    if node_modules is None:
        pytest.skip("@playwright/test npm package not installed locally")

    project_dir = tmp_path / "pw-ts-real"
    tests_dir = project_dir / "tests"
    tests_dir.mkdir(parents=True)

    link_target = project_dir / "node_modules"
    if not link_target.exists():
        os.symlink(node_modules, link_target, target_is_directory=True)

    (project_dir / "playwright.config.ts").write_text(
        """import { defineConfig } from '@playwright/test';
export default defineConfig({
  testDir: './tests',
  use: { headless: true },
});
""",
        encoding="utf-8",
    )
    (tests_dir / "smoke.spec.ts").write_text(
        f"""import {{ test, expect }} from '@playwright/test';

test('loads live qamesh fixture cleanly', async ({{ page }}) => {{
  await page.setExtraHTTPHeaders({{
    traceparent: process.env.TRACEPARENT || '',
  }});
  await page.goto('{local_test_server.base_url}/');
  await expect(page.locator('h1')).toHaveText('QAMesh Demo');
}});
""",
        encoding="utf-8",
    )

    runner, store = _make_runner(tmp_path, PlaywrightEnginePlugin(), "playwright")
    try:
        run, events = runner.run(
            engines=["playwright"],
            timeout_seconds=60.0,
            engine_options_override={
                "playwright": {
                    "mode": "ts_bridge",
                    "ts_project_dir": str(project_dir),
                }
            },
        )
        assert run.status == RunStatus.PASSED
        assert len(events) >= 1
        assert all(ev.status == EventStatus.PASSED for ev in events)
        assert any(
            r.headers.get("traceparent", "").startswith(f"00-{run.trace_id}-")
            for r in local_test_server.requests_for("/")
        )
    finally:
        store.close()


@pytest.mark.real_tools
def test_real_axe_core_wcag_audit(tmp_path: Path, local_test_server: Any) -> None:
    axe_path = resolve_axe_script_path()
    if axe_path is None:
        pytest.skip("axe-core JS bundle not found locally")

    runner, store = _make_runner(tmp_path, AccessibilityEnginePlugin(), "accessibility")
    try:
        run, events = runner.run(
            engines=["accessibility"],
            timeout_seconds=60.0,
            engine_options_override={
                "accessibility": {
                    "mode": "playwright_axe",
                    "base_url": local_test_server.base_url,
                    "targets": [
                        {"name": "clean_page", "url": "/a11y-clean"},
                        {"name": "broken_page", "url": "/a11y-issues"},
                    ],
                }
            },
        )
        assert run.status == RunStatus.FAILED
        assert len(events) == 2
        assert all(ev.metadata.get("scanner") == "axe-core" for ev in events)
        assert events[0].status == EventStatus.PASSED
        assert events[1].status == EventStatus.FAILED
    finally:
        store.close()


@pytest.mark.real_tools
def test_real_pa11y_cli_audit(tmp_path: Path, local_test_server: Any) -> None:
    if shutil.which("pa11y") is None:
        pytest.skip("pa11y CLI not installed on PATH")

    pa11y_cfg = tmp_path / "pa11y.json"
    chrome_cfg: dict[str, Any] = {"args": ["--no-sandbox", "--disable-setuid-sandbox"]}
    if env_exec := os.environ.get("PUPPETEER_EXECUTABLE_PATH"):
        chrome_cfg["executablePath"] = env_exec
    pa11y_cfg.write_text(json.dumps({"chromeLaunchConfig": chrome_cfg}), encoding="utf-8")

    runner, store = _make_runner(tmp_path, AccessibilityEnginePlugin(), "accessibility")
    try:
        run, events = runner.run(
            engines=["accessibility"],
            timeout_seconds=60.0,
            engine_options_override={
                "accessibility": {
                    "mode": "pa11y",
                    "base_url": local_test_server.base_url,
                    "pa11y_args": ["--config", str(pa11y_cfg)],
                    "targets": [
                        {"name": "clean_page", "url": "/a11y-clean"},
                        {"name": "broken_page", "url": "/a11y-issues"},
                    ],
                }
            },
        )
        assert len(events) == 2
        assert events[0].status == EventStatus.PASSED
        assert events[1].status == EventStatus.FAILED
        assert run.status == RunStatus.FAILED
    finally:
        store.close()


@pytest.mark.real_tools
def test_real_promptfoo_cli_eval(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if shutil.which("npx") is None or shutil.which("promptfoo") is None:
        pytest.skip("promptfoo CLI / npx not installed locally")

    class _LocalEvalHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return None

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length > 0:
                self.rfile.read(length)
            body = b"QAMesh unifies hybrid QA execution and W3C tracing."
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _LocalEvalHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()

    monkeypatch.setenv("PROMPTFOO_DISABLE_TELEMETRY", "1")
    monkeypatch.setenv("PROMPTFOO_DISABLE_UPDATE", "1")

    pf_cfg = tmp_path / "promptfooconfig.yaml"
    pf_template = """
prompts:
  - "Describe {{topic}} concisely."
providers:
  - id: http
    config:
      url: http://127.0.0.1:__PORT__/eval
      method: POST
      body:
        prompt: "{{prompt}}"
tests:
  - vars:
      topic: QAMesh
    assert:
      - type: icontains
        value: W3C tracing
"""
    pf_cfg.write_text(pf_template.replace("__PORT__", str(port)), encoding="utf-8")

    runner, store = _make_runner(tmp_path, EvalsEnginePlugin(), "evals")
    try:
        run, events = runner.run(
            engines=["evals"],
            timeout_seconds=60.0,
            engine_options_override={
                "evals": {
                    "mode": "promptfoo",
                    "promptfoo_config": str(pf_cfg),
                    "promptfoo_args": ["--no-cache"],
                }
            },
        )
        assert run.status == RunStatus.PASSED
        assert len(events) >= 1
        assert all(ev.status == EventStatus.PASSED for ev in events)
    finally:
        store.close()
        srv.shutdown()
        srv.server_close()
