"""Unit tests for Phase 2 static discovery, planning, permission policy, and trends."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from qamesh.core.config import EngineInstanceConfig, PermissionProfile, QAMeshConfig, StorageConfig
from qamesh.core.discovery import create_test_plan, discover_routes, inspect_project
from qamesh.core.events import (
    EventSchemaV1,
    EventStatus,
    EvidenceKind,
    EvidenceRef,
    ExecutionError,
    LayerType,
    RunRecord,
    RunStatus,
    new_span_id,
    new_trace_id,
)
from qamesh.core.execution import ExecutionPolicy, ExecutionPolicyError, PermissionDeniedError
from qamesh.core.plugins import PluginRegistry
from qamesh.core.reporting import (
    compute_quality_trends,
    correlate_trace_evidence,
    inspect_failure_event,
)
from qamesh.core.storage import SQLiteStore
from qamesh.engines.api import ApiEnginePlugin
from qamesh.engines.dummy import DummyEnginePlugin
from qamesh.engines.playwright import PlaywrightEnginePlugin


def test_execution_policy_permission_profiles_and_timeout_bounds() -> None:
    ro = ExecutionPolicy(
        permission_profile=PermissionProfile.READ_ONLY,
        default_timeout_seconds=60.0,
        max_timeout_seconds=120.0,
    )
    with pytest.raises(PermissionDeniedError):
        ro.require_execute("run_suite")
    with pytest.raises(PermissionDeniedError):
        ro.require_author("generate_test")

    ex = ExecutionPolicy(
        permission_profile=PermissionProfile.EXECUTE,
        default_timeout_seconds=60.0,
        max_timeout_seconds=120.0,
    )
    ex.require_execute("run_suite")
    with pytest.raises(PermissionDeniedError):
        ex.require_author("generate_test")

    assert ex.resolve_timeout(None) == 60.0
    assert ex.resolve_timeout(300.0) == 120.0
    with pytest.raises(ExecutionPolicyError):
        ex.resolve_timeout(0.0)


def test_static_project_inspection_route_discovery_and_test_planning(
    tmp_path: Path,
    sqlite_store: SQLiteStore,
) -> None:
    (tmp_path / "playwright.config.ts").write_text("export default {};\n", encoding="utf-8")
    (tmp_path / "tests" / "api").mkdir(parents=True)
    (tmp_path / "tests" / "e2e").mkdir(parents=True)

    (tmp_path / "tests" / "api" / "test_orders.py").write_text(
        """
import httpx

def test_list_orders(qamesh_httpx_client):
    qamesh_httpx_client.get("/api/orders")

class TestCheckout:
    def test_create_order(self):
        httpx.post("/api/orders")
""",
        encoding="utf-8",
    )
    (tmp_path / "tests" / "e2e" / "checkout.spec.ts").write_text(
        """
test('completes checkout', async ({ page }) => {
  await page.goto('/checkout');
  await fetch('/api/cart');
});
""",
        encoding="utf-8",
    )

    cfg = QAMeshConfig(
        project_name="shop-app",
        environment="staging",
        storage=StorageConfig(sqlite_path=tmp_path / "qamesh.db"),
        engines={
            "api": EngineInstanceConfig(
                enabled=True,
                options={
                    "api_token": "very-secret-token",
                    "requests": [
                        {"name": "health", "method": "GET", "url": "/health"},
                    ],
                },
            ),
            "playwright": EngineInstanceConfig(
                enabled=True,
                options={
                    "scenarios": [
                        {
                            "name": "landing_smoke",
                            "actions": [{"action": "goto", "url": "/landing"}],
                        }
                    ]
                },
            ),
        },
    )

    registry = PluginRegistry()
    registry.register_plugin(DummyEnginePlugin(), name="dummy")
    registry.register_plugin(ApiEnginePlugin(), name="api")
    registry.register_plugin(PlaywrightEnginePlugin(), name="playwright")

    inspection = inspect_project(
        config=cfg,
        registry=registry,
        store=sqlite_store,
        root_dir=tmp_path,
    )
    assert inspection.config["engines"]["api"]["options"]["api_token"] == "***REDACTED***"
    assert inspection.playwright_configs == ["playwright.config.ts"]
    assert len(inspection.test_files) == 2

    routes = discover_routes(config=cfg, root_dir=tmp_path)
    route_urls = {r.route for r in routes.routes}
    assert {"/health", "/api/orders", "/landing", "/checkout", "/api/cart"}.issubset(route_urls)

    api_only = discover_routes(config=cfg, root_dir=tmp_path, layer=LayerType.API, contains="order")
    assert all(r.layer == LayerType.API for r in api_only.routes)
    assert any(r.route == "/api/orders" for r in api_only.routes)

    plan = create_test_plan(
        config=cfg,
        registry=registry,
        root_dir=tmp_path,
        target_layers=[LayerType.WEB],
        test_filter="landing",
        suite_name="web-smoke",
    )
    assert [step.engine for step in plan.steps] == ["playwright"]
    assert plan.steps[0].suite_name == "web-smoke"
    assert plan.steps[0].test_filters == ["landing"]


def test_failure_inspection_redaction_and_quality_trends(
    tmp_path: Path,
    sqlite_store: SQLiteStore,
) -> None:
    trace_id = new_trace_id()
    t0 = datetime(2026, 3, 1, 10, 0, 0, tzinfo=UTC)

    net_file = tmp_path / "net.json"
    net_file.write_text(
        json.dumps(
            {
                "url": "/api/pay",
                "request_headers": {"Authorization": "Bearer raw-secret-in-file"},
                "api_token": "leak-me-not",
                "status_code": 500,
            }
        ),
        encoding="utf-8",
    )

    run1 = RunRecord(
        run_id="r_fail",
        project_name="pay",
        engines=["api", "playwright"],
        status=RunStatus.FAILED,
        trace_id=trace_id,
        started_at=t0,
        ended_at=t0 + timedelta(milliseconds=250),
        duration_ms=250.0,
        total_events=2,
        passed_events=1,
        failed_events=1,
    )
    sqlite_store.create_run(run1)

    ev_fail = EventSchemaV1(
        run_id="r_fail",
        trace_id=trace_id,
        span_id=new_span_id(),
        engine_name="api",
        layer=LayerType.API,
        suite_name="payments",
        test_case="test_charge",
        status=EventStatus.FAILED,
        started_at=t0,
        ended_at=t0 + timedelta(milliseconds=120),
        evidence=[
            EvidenceRef(
                kind=EvidenceKind.NETWORK,
                path=str(net_file),
                media_type="application/json",
            )
        ],
        error=ExecutionError(error_type="ApiAssertionError", message="Expected 200, got 500"),
        metadata={"correlated_traceparents": [f"00-{trace_id}-1111111111111111-01"]},
    )
    ev_pass = EventSchemaV1(
        run_id="r_fail",
        trace_id=trace_id,
        span_id=new_span_id(),
        engine_name="playwright",
        layer=LayerType.WEB,
        suite_name="payments",
        test_case="checkout_ui",
        status=EventStatus.PASSED,
        started_at=t0 + timedelta(milliseconds=120),
        ended_at=t0 + timedelta(milliseconds=250),
    )
    sqlite_store.save_events([ev_fail, ev_pass])

    run2 = RunRecord(
        run_id="r_pass",
        project_name="pay",
        engines=["api"],
        status=RunStatus.PASSED,
        started_at=t0 + timedelta(seconds=5),
        ended_at=t0 + timedelta(seconds=5, milliseconds=100),
        duration_ms=100.0,
        total_events=1,
        passed_events=1,
    )
    sqlite_store.create_run(run2)
    sqlite_store.save_events(
        [
            EventSchemaV1(
                run_id="r_pass",
                engine_name="api",
                layer=LayerType.API,
                suite_name="payments",
                test_case="test_charge",
                status=EventStatus.PASSED,
            )
        ]
    )

    inspected = inspect_failure_event(sqlite_store, run_id="r_fail")
    assert inspected.confirmed_facts["error_message"] == "Expected 200, got 500"
    assert inspected.confirmed_facts["error_fingerprint"] == ev_fail.error_fingerprint
    assert len(inspected.evidence_excerpts) == 1
    excerpt = inspected.evidence_excerpts[0].excerpt or ""
    assert "leak-me-not" not in excerpt
    assert "***REDACTED***" in excerpt
    assert len(inspected.related_events_in_trace) == 1

    correlated = correlate_trace_evidence(sqlite_store, trace_id=trace_id)
    assert [layer.value for layer in correlated.layers_present] == ["api", "web"]
    assert len(correlated.traceparent_links) == 2

    trends = compute_quality_trends(sqlite_store, limit=10)
    assert trends.total_runs == 2
    assert trends.overall_pass_rate == round(2 / 3, 4)
    assert trends.layer_pass_rates["web"] == 1.0
    assert trends.layer_pass_rates["api"] == 0.5
    assert len(trends.top_failure_fingerprints) == 1
