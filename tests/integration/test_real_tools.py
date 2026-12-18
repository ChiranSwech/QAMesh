"""Non-stubbed real-tool integration suite executed cleanly offline in the CI real-tools lane."""

from __future__ import annotations

import importlib
import json
import os
import shutil
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, NoReturn

import pytest

from qamesh.core.config import ExecutionConfig, QAMeshConfig, StorageConfig
from qamesh.core.events import EventStatus, LayerType, RunStatus
from qamesh.core.execution import ExecutionRunner
from qamesh.core.plugins import PluginRegistry
from qamesh.core.storage import SQLiteStore
from qamesh.engines.accessibility import AccessibilityEnginePlugin
from qamesh.engines.accessibility.scanner import resolve_axe_script_path
from qamesh.engines.evals import EvalsEnginePlugin
from qamesh.engines.k6 import K6EnginePlugin
from qamesh.engines.mobilewright import MobilewrightEnginePlugin
from qamesh.engines.playwright import PlaywrightEnginePlugin


def _skip_or_fail_required(reason: str) -> NoReturn:
    if os.environ.get("QAMESH_REQUIRE_REAL_TOOLS", "").strip() == "1":
        pytest.fail(f"Required real-tool integration unavailable in CI: {reason}")
    pytest.skip(reason)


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


def _link_node_modules(node_modules: Path, link_target: Path) -> None:
    if link_target.exists():
        return
    try:
        os.symlink(node_modules, link_target, target_is_directory=True)
    except OSError:
        if os.name == "nt":
            try:
                winapi = importlib.import_module("_winapi")
                create_junction = getattr(winapi, "CreateJunction", None)
                if callable(create_junction):
                    create_junction(str(node_modules), str(link_target))
                    return
            except OSError:
                pass
        shutil.copytree(node_modules, link_target, symlinks=True, dirs_exist_ok=True)


def _cleanup_node_modules(link_target: Path) -> None:
    if os.path.islink(link_target):
        link_target.unlink()
    elif os.name == "nt" and os.path.isdir(link_target):
        is_junction = getattr(os.path, "isjunction", None)
        if callable(is_junction) and is_junction(link_target):
            os.rmdir(link_target)


@pytest.mark.real_tools
def test_real_k6_load_execution(tmp_path: Path, local_test_server: Any) -> None:
    if shutil.which("k6") is None:
        _skip_or_fail_required("k6 binary not installed on PATH")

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
        _skip_or_fail_required("npx not installed on PATH")
    node_modules = _find_node_modules_with_pkg("@playwright/test")
    if node_modules is None:
        _skip_or_fail_required("@playwright/test npm package not installed locally")

    project_dir = tmp_path / "pw-ts-real"
    tests_dir = project_dir / "tests"
    tests_dir.mkdir(parents=True)

    link_target = project_dir / "node_modules"
    _link_node_modules(node_modules, link_target)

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
        _cleanup_node_modules(link_target)


@pytest.mark.real_tools
def test_real_axe_core_wcag_audit(tmp_path: Path, local_test_server: Any) -> None:
    axe_path = resolve_axe_script_path()
    if axe_path is None:
        _skip_or_fail_required("axe-core JS bundle not found locally")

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
        _skip_or_fail_required("pa11y CLI not installed on PATH")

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
        _skip_or_fail_required("promptfoo CLI / npx not installed locally")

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


@pytest.mark.real_tools
def test_real_mobilewright_ts_bridge_execution(tmp_path: Path, local_test_server: Any) -> None:
    """Verify @mobilewright/test TypeScript bridge and W3C traceparent using a virtual noopDriver.

    Note: noopDriver is an in-process virtual driver (not a native Android/iOS device daemon).
    """
    if shutil.which("npx") is None:
        _skip_or_fail_required("npx not installed on PATH")
    node_modules = _find_node_modules_with_pkg("@mobilewright/test") or _find_node_modules_with_pkg(
        "mobilewright"
    )
    if node_modules is None:
        _skip_or_fail_required("@mobilewright/test npm package not installed locally")

    project_dir = tmp_path / "mw-ts-real"
    tests_dir = project_dir / "tests"
    tests_dir.mkdir(parents=True)

    link_target = project_dir / "node_modules"
    _link_node_modules(node_modules, link_target)

    (project_dir / "mobilewright.config.ts").write_text(
        """import { defineConfig } from 'mobilewright';

const noopDriver = {
  async allocate() {
    return {
      deviceId: 'virtual-android-1',
      platform: 'android',
      driver: 'noop',
      type: 'emulator',
      model: 'Virtual Pixel',
      osVersion: '14',
    };
  },
  async release() {},
  async connect() {
    return { deviceId: 'virtual-android-1', platform: 'android', driver: 'noop' };
  },
  async disconnect() {},
};

export default defineConfig({
  testDir: './tests',
  platform: 'android',
  driver: noopDriver as any,
});
""",
        encoding="utf-8",
    )
    (tests_dir / "mobile.spec.ts").write_text(
        f"""import {{ test, expect }} from '@mobilewright/test';

test('mobilewright runner propagates W3C traceparent cleanly', async ({{ device }}) => {{
  expect(device.id).toBe('virtual-android-1');
  const tp = process.env.TRACEPARENT || '';
  expect(tp.startsWith('00-')).toBe(true);
  const res = await fetch('{local_test_server.base_url}/api/health', {{
    headers: {{ traceparent: tp }},
  }});
  expect(res.status).toBe(200);
}});
""",
        encoding="utf-8",
    )

    runner, store = _make_runner(tmp_path, MobilewrightEnginePlugin(), "mobile")
    try:
        run, events = runner.run(
            engines=["mobile"],
            timeout_seconds=60.0,
            engine_options_override={
                "mobile": {
                    "mode": "ts_bridge",
                    "ts_project_dir": str(project_dir),
                }
            },
        )
        assert run.status == RunStatus.PASSED, (
            f"Mobilewright run failed: status={run.status}, "
            f"events={[ev.model_dump(mode='json') for ev in events]}"
        )
        assert len(events) >= 1
        assert all(
            ev.layer == LayerType.MOBILE and ev.status == EventStatus.PASSED for ev in events
        )
        assert any(
            r.headers.get("traceparent", "").startswith(f"00-{run.trace_id}-")
            for r in local_test_server.requests_for("/api/health")
        )
    finally:
        store.close()
        _cleanup_node_modules(link_target)


@pytest.mark.real_tools
def test_real_mobilewright_native_device_optional(tmp_path: Path) -> None:
    """Optional real Android/iOS native mobilecli execution when device endpoint is configured.

    Kept explicitly optional in headless CI (even under QAMESH_REQUIRE_REAL_TOOLS=1) when no
    physical device/emulator daemon URL is provided in QAMESH_MOBILEWRIGHT_NATIVE_WS_URL.
    """
    native_ws_url = os.environ.get("QAMESH_MOBILEWRIGHT_NATIVE_WS_URL", "").strip()
    if not native_ws_url:
        pytest.skip(
            "Optional native Android/iOS mobilecli device endpoint not configured "
            "(set QAMESH_MOBILEWRIGHT_NATIVE_WS_URL to execute against hardware/emulator)"
        )

    runner, store = _make_runner(tmp_path, MobilewrightEnginePlugin(), "mobile")
    try:
        run, events = runner.run(
            engines=["mobile"],
            timeout_seconds=60.0,
            engine_options_override={
                "mobile": {
                    "mode": "native",
                    "ws_url": native_ws_url,
                    "auto_start_daemon": False,
                }
            },
        )
        assert run.status in (RunStatus.PASSED, RunStatus.FAILED)
        assert len(events) >= 1
        assert events[0].layer == LayerType.MOBILE
    finally:
        store.close()


@pytest.mark.real_tools
def test_real_deepeval_library_execution(tmp_path: Path) -> None:
    try:
        deepeval = importlib.import_module("deepeval")
        de_metrics = importlib.import_module("deepeval.metrics")
        de_tc = importlib.import_module("deepeval.test_case")
    except ImportError:
        _skip_or_fail_required("deepeval Python package not installed in environment")

    BaseMetric = de_metrics.BaseMetric
    LLMTestCase = de_tc.LLMTestCase

    class _KeywordMatchMetric(BaseMetric):
        def __init__(self, threshold: float = 0.7) -> None:
            self.threshold = threshold
            self.score = 0.0
            self.reason = ""
            self.success = False

        def measure(self, test_case: Any) -> float:
            expected_words = set(str(test_case.expected_output or "").lower().split())
            actual_words = set(str(test_case.actual_output or "").lower().split())
            overlap = len(expected_words & actual_words) / max(1, len(expected_words))
            self.score = round(overlap, 4)
            self.success = self.score >= self.threshold
            self.reason = f"keyword_overlap={self.score}"
            return self.score

        async def a_measure(self, test_case: Any) -> float:
            return self.measure(test_case)

        def is_successful(self) -> bool:
            return bool(self.success)

        @property
        def __name__(self) -> str:
            return "keyword_match"

    tc = LLMTestCase(
        input="What is QAMesh?",
        actual_output="QAMesh unifies hybrid QA execution and W3C tracing.",
        expected_output="QAMesh unifies QA tracing.",
    )
    metric = _KeywordMatchMetric(threshold=0.7)
    eval_kwargs: dict[str, Any] = {"test_cases": [tc], "metrics": [metric]}
    eval_res = deepeval.evaluate(**eval_kwargs)
    raw_results = getattr(eval_res, "test_results", eval_res)
    payload_cases: list[dict[str, Any]] = []
    for idx, tr in enumerate(raw_results, start=1):
        m_items = [
            {
                "name": str(getattr(m, "name", "keyword_match")),
                "score": float(getattr(m, "score", 0.0) or 0.0),
                "threshold": float(getattr(m, "threshold", 0.7) or 0.7),
                "success": bool(getattr(m, "success", False)),
                "reason": getattr(m, "reason", None),
            }
            for m in (getattr(tr, "metrics_data", None) or [])
        ]
        payload_cases.append(
            {
                "name": str(getattr(tr, "name", f"deepeval_real_{idx}")),
                "input": str(getattr(tr, "input", tc.input)),
                "actualOutput": str(getattr(tr, "actual_output", tc.actual_output)),
                "expectedOutput": str(getattr(tr, "expected_output", tc.expected_output)),
                "success": bool(getattr(tr, "success", metric.is_successful())),
                "metricsData": m_items,
            }
        )

    report_path = tmp_path / "deepeval-real.json"
    report_path.write_text(json.dumps({"testCases": payload_cases}), encoding="utf-8")

    runner, store = _make_runner(tmp_path, EvalsEnginePlugin(), "evals")
    try:
        run, events = runner.run(
            engines=["evals"],
            timeout_seconds=30.0,
            engine_options_override={"evals": {"deepeval_report_path": str(report_path)}},
        )
        assert run.status == RunStatus.PASSED
        assert len(events) == 1
        assert events[0].status == EventStatus.PASSED
        assert events[0].metadata["framework"] == "deepeval"
        assert events[0].metrics["eval_score"] >= 0.7
        assert events[0].metrics["metric_keyword_match"] >= 0.7
    finally:
        store.close()


@pytest.mark.real_tools
def test_real_ragas_library_execution(tmp_path: Path) -> None:
    try:
        ragas_schema = importlib.import_module("ragas.dataset_schema")
        ragas_metrics = importlib.import_module("ragas.metrics")
    except ImportError:
        _skip_or_fail_required("ragas Python package not installed in environment")

    SingleTurnSample = ragas_schema.SingleTurnSample
    ExactMatch = ragas_metrics.ExactMatch
    StringPresence = ragas_metrics.StringPresence

    sample = SingleTurnSample(
        user_input="Which protocol correlates spans in QAMesh?",
        response="W3C Trace Context traceparent",
        reference="traceparent",
    )
    sp_score = float(StringPresence().single_turn_score(sample))
    em_score = float(ExactMatch().single_turn_score(sample))

    ragas_report = tmp_path / "ragas-real.json"
    ragas_report.write_text(
        json.dumps(
            {
                "scores": [
                    {
                        "name": "ragas_string_presence_real",
                        "question": sample.user_input,
                        "answer": sample.response,
                        "ground_truth": sample.reference,
                        "string_presence": sp_score,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    assert 0.0 <= em_score <= 1.0

    runner, store = _make_runner(tmp_path, EvalsEnginePlugin(), "evals")
    try:
        run, events = runner.run(
            engines=["evals"],
            timeout_seconds=30.0,
            engine_options_override={"evals": {"ragas_report_path": str(ragas_report)}},
        )
        assert run.status == RunStatus.PASSED
        assert len(events) == 1
        assert events[0].status == EventStatus.PASSED
        assert events[0].metadata["framework"] == "ragas"
        assert events[0].metrics["metric_string_presence"] == 1.0
    finally:
        store.close()
