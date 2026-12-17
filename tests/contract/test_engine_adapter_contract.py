"""Reusable EngineAdapter contract tests validating lifecycle and event conformance."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from qamesh.core.config import QAMeshConfig
from qamesh.core.contracts import (
    EngineAdapter,
    EngineContext,
    EngineResult,
    ExecutionRequest,
)
from qamesh.core.events import (
    EVENT_SCHEMA_VERSION,
    EventSchemaV1,
    EventStatus,
    RunStatus,
    new_trace_id,
)
from qamesh.core.execution import ExecutionRunner
from qamesh.core.plugins import PluginRegistry
from qamesh.core.storage import SQLiteStore
from qamesh.engines.accessibility import AccessibilityEngineAdapter
from qamesh.engines.api import ApiEngineAdapter
from qamesh.engines.dummy import DummyEngineAdapter
from qamesh.engines.evals import EvalsEngineAdapter
from qamesh.engines.explore import ExplorationEngineAdapter
from qamesh.engines.k6 import K6EngineAdapter
from qamesh.engines.mobilewright import MobilewrightEngineAdapter
from qamesh.engines.playwright import PlaywrightEngineAdapter


def _dummy_case(_tmp_path: Path, _base_url: str) -> tuple[EngineAdapter, dict[str, Any]]:
    return DummyEngineAdapter(), {}


def _api_httpx_case(_tmp_path: Path, base_url: str) -> tuple[EngineAdapter, dict[str, Any]]:
    return (
        ApiEngineAdapter(),
        {
            "mode": "httpx",
            "base_url": base_url,
            "requests": [
                {
                    "name": "health",
                    "method": "GET",
                    "url": "/api/health",
                    "expected_status": 200,
                    "expected_json_contains": {"status": "ok"},
                }
            ],
        },
    )


def _api_pytest_case(tmp_path: Path, base_url: str) -> tuple[EngineAdapter, dict[str, Any]]:
    test_file = tmp_path / "test_contract_api.py"
    test_file.write_text(
        f"""
def test_contract_api_endpoint(qamesh_httpx_client):
    resp = qamesh_httpx_client.get("{base_url}/api/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"
""",
        encoding="utf-8",
    )
    return (
        ApiEngineAdapter(),
        {
            "mode": "pytest",
            "base_url": base_url,
            "pytest_paths": [str(test_file)],
        },
    )


def _playwright_native_case(_tmp_path: Path, base_url: str) -> tuple[EngineAdapter, dict[str, Any]]:
    return (
        PlaywrightEngineAdapter(),
        {
            "mode": "native",
            "browser": "chromium",
            "headless": True,
            "base_url": base_url,
            "scenarios": [
                {
                    "name": "contract_home",
                    "actions": [
                        {"action": "goto", "url": "/"},
                        {"action": "assert_visible", "selector": "h1"},
                    ],
                }
            ],
        },
    )


def _playwright_ts_bridge_case(
    tmp_path: Path,
    _base_url: str,
) -> tuple[EngineAdapter, dict[str, Any]]:
    shot = tmp_path / "ts-shot.png"
    shot.write_bytes(b"\x89PNG\r\n\x1a\n")
    stub = tmp_path / "stub_pw_runner.py"
    stub.write_text(
        f"""
import json, os, pathlib
report = {{
  "suites": [{{
    "title": "smoke.spec.ts",
    "file": "tests/smoke.spec.ts",
    "specs": [{{
      "title": "loads home",
      "file": "tests/smoke.spec.ts",
      "tests": [{{
        "projectName": "chromium",
        "status": "expected",
        "results": [{{
          "status": "passed",
          "duration": 42,
          "startTime": "2026-02-01T00:00:00.000Z",
          "attachments": [{{
            "name": "screenshot",
            "contentType": "image/png",
            "path": {json.dumps(str(shot))}
          }}]
        }}]
      }}]
    }}]
  }}]
}}
out = pathlib.Path(os.environ["PLAYWRIGHT_JSON_OUTPUT_NAME"])
out.write_text(json.dumps(report), encoding="utf-8")
""",
        encoding="utf-8",
    )
    # Note: json module imported in stub script above
    return (
        PlaywrightEngineAdapter(),
        {
            "mode": "ts_bridge",
            "ts_project_dir": str(tmp_path),
            "ts_command": [sys.executable, str(stub)],
        },
    )


def _mobile_ts_bridge_case(
    tmp_path: Path,
    _base_url: str,
) -> tuple[EngineAdapter, dict[str, Any]]:
    shot = tmp_path / "mobile-shot.png"
    shot.write_bytes(b"\x89PNG\r\n\x1a\n")
    stub = tmp_path / "stub_mobile_runner.py"
    stub.write_text(
        f"""
import json, os, pathlib
report = {{
  "tests": [{{
    "name": "login on android",
    "suite": "mobile_smoke",
    "status": "passed",
    "duration_ms": 55,
    "device_info": {{"profile_name": "pixel_8", "platform": "android"}},
    "attachments": [{{
      "name": "screenshot",
      "contentType": "image/png",
      "path": {json.dumps(str(shot))}
    }}]
  }}]
}}
out = pathlib.Path(os.environ["MOBILEWRIGHT_JSON_OUTPUT_NAME"])
out.write_text(json.dumps(report), encoding="utf-8")
""",
        encoding="utf-8",
    )
    return (
        MobilewrightEngineAdapter(),
        {
            "mode": "ts_bridge",
            "ts_project_dir": str(tmp_path),
            "ts_command": [sys.executable, str(stub)],
        },
    )


def _accessibility_axe_case(
    _tmp_path: Path,
    base_url: str,
) -> tuple[EngineAdapter, dict[str, Any]]:
    return (
        AccessibilityEngineAdapter(),
        {
            "mode": "playwright_axe",
            "browser": "chromium",
            "headless": True,
            "base_url": base_url,
            "targets": [{"name": "clean_page", "url": "/a11y-clean"}],
        },
    )


def _accessibility_pa11y_case(
    tmp_path: Path,
    base_url: str,
) -> tuple[EngineAdapter, dict[str, Any]]:
    stub = tmp_path / "stub_pa11y.py"
    stub.write_text(
        """
import json
print(json.dumps([]))
""",
        encoding="utf-8",
    )
    return (
        AccessibilityEngineAdapter(),
        {
            "mode": "pa11y",
            "base_url": base_url,
            "targets": [{"name": "pa11y_clean", "url": "/a11y-clean"}],
            "pa11y_command": [sys.executable, str(stub), "{url}"],
        },
    )


def _k6_subprocess_case(
    tmp_path: Path,
    base_url: str,
) -> tuple[EngineAdapter, dict[str, Any]]:
    stub = tmp_path / "stub_k6.py"
    stub.write_text(
        """
import json, os, pathlib
summary = {
  "metrics": {
    "http_req_duration": {"values": {"avg": 18.2, "p(95)": 35.4, "p(99)": 44.1}},
    "http_req_failed": {"values": {"rate": 0.0}},
    "http_reqs": {"values": {"count": 25, "rate": 12.5}},
    "checks": {"values": {"rate": 1.0}}
  }
}
out_file = pathlib.Path(os.environ["QAMESH_K6_SUMMARY_EXPORT"])
out_file.write_text(json.dumps(summary), encoding="utf-8")
""",
        encoding="utf-8",
    )
    return (
        K6EngineAdapter(),
        {
            "k6_command": [sys.executable, str(stub)],
            "base_url": base_url,
            "profiles": [{"name": "health_load", "target_url": "/api/health"}],
        },
    )


def _evals_deterministic_case(
    _tmp_path: Path,
    _base_url: str,
) -> tuple[EngineAdapter, dict[str, Any]]:
    return (
        EvalsEngineAdapter(),
        {
            "mode": "deterministic",
            "cases": [
                {
                    "name": "rag_answer_quality",
                    "prompt": "What is QAMesh?",
                    "actual_output": "QAMesh unifies execution and evidence across test engines.",
                    "expected_output": "QAMesh unifies execution and evidence across test engines.",
                    "retrieval_context": ["QAMesh unifies execution and evidence across engines."],
                }
            ],
        },
    )


def _explore_web_case(
    _tmp_path: Path,
    base_url: str,
) -> tuple[EngineAdapter, dict[str, Any]]:
    return (
        ExplorationEngineAdapter(),
        {
            "mode": "web_explore",
            "base_url": base_url,
            "start_urls": ["/explore-home"],
            "personas": [{"name": "smoke_explorer", "max_steps": 2}],
        },
    )


CaseFactory = Callable[[Path, str], tuple[EngineAdapter, dict[str, Any]]]


@pytest.mark.contract
@pytest.mark.parametrize(
    "case_factory",
    [
        pytest.param(_dummy_case, id="dummy"),
        pytest.param(_api_httpx_case, id="api-httpx"),
        pytest.param(_api_pytest_case, id="api-pytest"),
        pytest.param(_playwright_native_case, id="playwright-native"),
        pytest.param(_playwright_ts_bridge_case, id="playwright-ts-bridge"),
        pytest.param(_mobile_ts_bridge_case, id="mobile-ts-bridge"),
        pytest.param(_accessibility_axe_case, id="accessibility-axe"),
        pytest.param(_accessibility_pa11y_case, id="accessibility-pa11y"),
        pytest.param(_k6_subprocess_case, id="k6-subprocess"),
        pytest.param(_evals_deterministic_case, id="evals-deterministic"),
        pytest.param(_explore_web_case, id="explore-web-persona"),
    ],
)
def test_engine_adapter_protocol_and_lifecycle_contract(
    case_factory: CaseFactory,
    tmp_path: Path,
    local_test_server: Any,
) -> None:
    adapter, options = case_factory(tmp_path, local_test_server.base_url)
    assert isinstance(adapter, EngineAdapter)

    meta = adapter.metadata
    assert meta.name
    assert meta.version

    adapter.validate_config({})
    adapter.validate_config(options)
    artifacts_dir = tmp_path / "artifacts" / meta.name
    artifacts_dir.mkdir(parents=True, exist_ok=True)

    emitted: list[EventSchemaV1] = []
    ctx = EngineContext(
        run_id="contract-run-1",
        trace_id=new_trace_id(),
        project_name="contract-project",
        environment="test",
        artifacts_dir=artifacts_dir,
        on_event=emitted.append,
    )
    req = ExecutionRequest(
        run_id=ctx.run_id,
        trace_id=ctx.trace_id,
        suite_name="contract-suite",
        environment=ctx.environment,
        options=options,
    )

    adapter.setup(ctx)
    try:
        result: EngineResult = adapter.execute(req, ctx)
    finally:
        adapter.teardown(ctx)

    assert result.engine_name == meta.name
    assert result.status == RunStatus.PASSED
    assert result.events, "Adapter contract expects at least one EventSchemaV1"

    for ev in result.events:
        validated = EventSchemaV1.model_validate(ev.model_dump(mode="python"))
        assert validated.schema_version == EVENT_SCHEMA_VERSION
        assert validated.status == EventStatus.PASSED
        assert validated.run_id == ctx.run_id
        assert validated.trace_id == ctx.trace_id
        assert validated.engine_name == meta.name
        for ref in validated.evidence:
            ref_path = Path(ref.path).resolve()
            assert ref_path.is_file(), f"Evidence file missing on disk: {ref.path}"
            assert ref.sha256 is not None, f"Evidence sha256 missing: {ref.path}"
            assert ctx.run_id not in ref_path.parts, (
                f"Unexpected run_id nesting under context.artifacts_dir: {ref.path}"
            )
            if artifacts_dir.resolve() in ref_path.parents:
                rel = ref_path.relative_to(artifacts_dir.resolve())
                assert meta.name not in rel.parts, (
                    f"Redundant engine subfolder nesting under context.artifacts_dir: {ref.path}"
                )


@pytest.mark.contract
def test_engine_invalid_config_and_crash_teardown(
    tmp_config: QAMeshConfig,
    sqlite_store: SQLiteStore,
    phase6_registry: PluginRegistry,
) -> None:
    dummy = phase6_registry.get_engine("dummy")
    with pytest.raises(ValueError):
        dummy.validate_config({"scenario": "nonexistent"})
    with pytest.raises(ValueError):
        dummy.validate_config({"count": 0})

    api = phase6_registry.get_engine("api")
    with pytest.raises(ValueError):
        api.validate_config({"mode": "invalid"})

    playwright = phase6_registry.get_engine("playwright")
    with pytest.raises(ValueError):
        playwright.validate_config({"browser": "invalid_browser"})

    mobile = phase6_registry.get_engine("mobile")
    with pytest.raises(ValueError):
        mobile.validate_config({"mode": "invalid_mode"})

    accessibility = phase6_registry.get_engine("accessibility")
    with pytest.raises(ValueError):
        accessibility.validate_config({"mode": "invalid_mode"})

    k6 = phase6_registry.get_engine("k6")
    with pytest.raises(ValueError):
        k6.validate_config({"profiles": [{"name": "bad", "vus": 0}]})

    evals = phase6_registry.get_engine("evals")
    with pytest.raises(ValueError):
        evals.validate_config({"mode": "invalid"})

    explore = phase6_registry.get_engine("explore")
    with pytest.raises(ValueError):
        explore.validate_config({"mode": "invalid"})

    runner = ExecutionRunner(config=tmp_config, registry=phase6_registry, store=sqlite_store)
    run_record, events = runner.run(
        engines=["dummy"],
        engine_options_override={"dummy": {"scenario": "error"}},
    )

    assert run_record.status == RunStatus.ERROR
    assert run_record.error_events == 1
    assert len(events) == 1
    assert events[0].error is not None
    assert "Simulated dummy engine crash" in events[0].error.message
