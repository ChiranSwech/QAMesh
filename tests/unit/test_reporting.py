"""Unit tests for deterministic reporting, failure clustering, and trace correlation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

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
from qamesh.core.reporting import (
    build_run_report,
    build_trace_report,
    format_run_report_markdown,
    format_run_report_text,
    format_team_summary_markdown,
    format_trace_report_text,
)


def test_build_run_report_layers_and_failure_clusters() -> None:
    trace_id = new_trace_id()
    t0 = datetime(2026, 2, 1, 10, 0, 0, tzinfo=UTC)
    run = RunRecord(
        run_id="run_rep_1",
        project_name="shop",
        environment="ci",
        engines=["api", "playwright"],
        status=RunStatus.FAILED,
        trace_id=trace_id,
        started_at=t0,
        ended_at=t0 + timedelta(milliseconds=350),
        duration_ms=350.0,
        total_events=3,
        passed_events=1,
        failed_events=2,
    )

    shared_err = ExecutionError(error_type="AssertionError", message="Expected status 200")
    ev_api = EventSchemaV1(
        run_id=run.run_id,
        trace_id=trace_id,
        span_id=new_span_id(),
        engine_name="api",
        layer=LayerType.API,
        suite_name="orders",
        test_case="test_checkout",
        status=EventStatus.FAILED,
        started_at=t0,
        ended_at=t0 + timedelta(milliseconds=100),
        evidence=[EvidenceRef(kind=EvidenceKind.NETWORK, path="artifacts/net.json")],
        error=shared_err,
    )
    ev_web_fail = EventSchemaV1(
        run_id=run.run_id,
        trace_id=trace_id,
        span_id=new_span_id(),
        engine_name="playwright",
        layer=LayerType.WEB,
        suite_name="orders",
        test_case="checkout_ui",
        status=EventStatus.FAILED,
        started_at=t0 + timedelta(milliseconds=100),
        ended_at=t0 + timedelta(milliseconds=300),
        evidence=[EvidenceRef(kind=EvidenceKind.SCREENSHOT, path="artifacts/shot.png")],
        error=shared_err,
    )
    ev_web_pass = EventSchemaV1(
        run_id=run.run_id,
        trace_id=trace_id,
        span_id=new_span_id(),
        engine_name="playwright",
        layer=LayerType.WEB,
        suite_name="orders",
        test_case="home_ui",
        status=EventStatus.PASSED,
        started_at=t0 + timedelta(milliseconds=300),
        ended_at=t0 + timedelta(milliseconds=350),
    )

    report = build_run_report(run, [ev_api, ev_web_fail, ev_web_pass])
    assert report.evidence_count == 2
    assert report.evidence_by_kind == {"network": 1, "screenshot": 1}
    assert [layer.layer for layer in report.layers] == [LayerType.API, LayerType.WEB]
    assert len(report.failure_clusters) == 2

    text = format_run_report_text(report)
    assert "QAMesh Run Report: run_rep_1 [FAILED]" in text
    assert "Failure Clusters:" in text
    assert "artifacts/shot.png" in text

    md = format_run_report_markdown(report)
    assert "# QAMesh Run Report: `run_rep_1`" in md
    assert "## Layer Breakdown" in md
    assert "## Events & W3C Trace Correlation" in md


def test_build_trace_report_correlates_multiple_runs() -> None:
    trace_id = new_trace_id()
    run1 = RunRecord(run_id="r1", project_name="shop", engines=["api"], trace_id=trace_id)
    run2 = RunRecord(run_id="r2", project_name="shop", engines=["playwright"], trace_id=trace_id)

    ev1 = EventSchemaV1(
        run_id="r1",
        trace_id=trace_id,
        engine_name="api",
        layer=LayerType.API,
        suite_name="api",
        test_case="health",
        status=EventStatus.PASSED,
        metadata={"correlated_traceparents": [f"00-{trace_id}-1111111111111111-01"]},
    )
    ev2 = EventSchemaV1(
        run_id="r2",
        trace_id=trace_id,
        engine_name="playwright",
        layer=LayerType.WEB,
        suite_name="web",
        test_case="home",
        status=EventStatus.PASSED,
    )

    trace_report = build_trace_report(trace_id, [run1, run2], [ev1, ev2])
    assert trace_report.total_events == 2
    assert len(trace_report.runs) == 2
    rendered = format_trace_report_text(trace_report)
    assert f"QAMesh Trace Correlation: {trace_id}" in rendered
    assert "backend_traceparents=" in rendered


def test_team_summary_is_concise_and_escapes_untrusted_markdown() -> None:
    trace_id = new_trace_id()
    run = RunRecord(
        run_id="team-summary-run",
        project_name="checkout <script>",
        environment="ci",
        engines=["api"],
        status=RunStatus.FAILED,
        trace_id=trace_id,
        total_events=1,
        failed_events=1,
    )
    event = EventSchemaV1(
        run_id=run.run_id,
        trace_id=trace_id,
        engine_name="api",
        layer=LayerType.API,
        suite_name="checkout",
        test_case="test_payment",
        status=EventStatus.FAILED,
        error=ExecutionError(
            error_type="AssertionError",
            message="unexpected <script>| `payload`",
        ),
    )

    rendered = format_team_summary_markdown(build_run_report(run, [event]))

    assert "# QAMesh Team Summary" in rendered
    assert "**Release decision:" in rendered
    assert "## Top issues" in rendered
    assert "[Interactive dashboard](index.html)" in rendered
    assert "checkout" in rendered
    assert "<script>" not in rendered
    assert "\\|" in rendered
    assert "\\`payload\\`" in rendered


def test_team_summary_shows_notification_delivery_outcomes() -> None:
    run = RunRecord(
        run_id="delivery-summary-run",
        project_name="checkout",
        environment="ci",
        engines=["dummy"],
        status=RunStatus.PASSED,
        trace_id=new_trace_id(),
        metadata={
            "notification_deliveries": [
                {"notifier": "slack", "status": "sent"},
                {
                    "notifier": "jira",
                    "status": "failed",
                    "error": "Transport error: Bearer ***REDACTED***",
                },
                {"notifier": "teams", "status": "skipped_by_policy"},
            ]
        },
    )

    report = build_run_report(run, [])
    rendered = format_team_summary_markdown(report)
    detailed = format_run_report_markdown(report)

    assert "## Notification delivery" in rendered
    assert "**slack:** `sent`" in rendered
    assert "**jira:** `failed`" in rendered
    assert "**teams:** `skipped by policy`" in rendered
    assert "## Notification delivery" in detailed
    assert "**jira:** `failed`" in detailed


def test_phase1_readiness_evidence_completeness_and_regression(tmp_path: object) -> None:
    from qamesh.core.reporting import (
        build_regression_summary,
        compute_evidence_completeness,
        compute_quality_trends,
    )
    from qamesh.core.storage import SQLiteStore

    trace_id = new_trace_id()
    t0 = datetime(2026, 2, 1, 10, 0, 0, tzinfo=UTC)
    err_old = ExecutionError(error_type="AssertionError", message="Old bug")
    err_new = ExecutionError(error_type="TimeoutError", message="Checkout timed out")

    base_run = RunRecord(
        run_id="run_base",
        project_name="shop",
        environment="ci",
        engines=["api"],
        status=RunStatus.FAILED,
        trace_id=trace_id,
        started_at=t0,
        ended_at=t0 + timedelta(milliseconds=500),
        duration_ms=500.0,
        total_events=3,
        passed_events=1,
        failed_events=1,
        skipped_events=1,
    )
    base_events = [
        EventSchemaV1(
            run_id="run_base",
            trace_id=trace_id,
            engine_name="api",
            layer=LayerType.API,
            suite_name="orders",
            test_case="test_pass_then_fail",
            status=EventStatus.PASSED,
            duration_ms=100.0,
        ),
        EventSchemaV1(
            run_id="run_base",
            trace_id=trace_id,
            engine_name="api",
            layer=LayerType.API,
            suite_name="orders",
            test_case="test_old_bug",
            status=EventStatus.FAILED,
            duration_ms=150.0,
            error=err_old,
            error_fingerprint="fp_old",
        ),
        EventSchemaV1(
            run_id="run_base",
            trace_id=trace_id,
            engine_name="api",
            layer=LayerType.API,
            suite_name="orders",
            test_case="test_skipped",
            status=EventStatus.SKIPPED,
        ),
    ]

    target_run = RunRecord(
        run_id="run_target",
        project_name="shop",
        environment="ci",
        engines=["api"],
        status=RunStatus.FAILED,
        trace_id=trace_id,
        started_at=t0 + timedelta(minutes=5),
        ended_at=t0 + timedelta(minutes=5, milliseconds=800),
        duration_ms=800.0,
        total_events=3,
        passed_events=1,
        failed_events=1,
        skipped_events=1,
    )
    target_events = [
        EventSchemaV1(
            run_id="run_target",
            trace_id=trace_id,
            engine_name="api",
            layer=LayerType.API,
            suite_name="orders",
            test_case="test_pass_then_fail",
            status=EventStatus.FAILED,
            duration_ms=450.0,
            error=err_new,
            error_fingerprint="fp_new",
        ),
        EventSchemaV1(
            run_id="run_target",
            trace_id=trace_id,
            engine_name="api",
            layer=LayerType.API,
            suite_name="orders",
            test_case="test_old_bug",
            status=EventStatus.PASSED,
            duration_ms=120.0,
        ),
        EventSchemaV1(
            run_id="run_target",
            trace_id=trace_id,
            engine_name="api",
            layer=LayerType.API,
            suite_name="orders",
            test_case="test_skipped",
            status=EventStatus.SKIPPED,
        ),
    ]

    comp = compute_evidence_completeness(target_events)
    assert comp.status == "missing"
    assert comp.failed_events_missing_evidence == 1
    assert comp.missing_evidence_tests == ["orders::test_pass_then_fail"]

    reg = build_regression_summary(base_run, base_events, target_run, target_events)
    assert reg.new_regressions == ["api::orders::test_pass_then_fail"]
    assert reg.fixes_verified == ["api::orders::test_old_bug"]
    assert len(reg.duration_regressions) == 1
    assert reg.duration_regressions[0]["delta_ms"] == 350.0

    report = build_run_report(
        target_run,
        target_events,
        baseline_run=base_run,
        baseline_events=base_events,
        historical_run_count=2,
    )
    assert report.quality_readiness is not None
    assert report.quality_readiness.status == "not_ready"
    # Executed pass rate excludes skipped: 1 passed / 2 executed = 0.5 (not 1/3)
    assert report.quality_readiness.executed_pass_rate == 0.5
    assert report.executive_summary is not None
    assert report.executive_summary.skipped_events == 1
    assert report.failure_clusters[0].is_new is True
    assert report.failure_clusters[0].first_seen_run_id == "run_target"

    md = format_run_report_markdown(report)
    assert "## Executive Summary" in md
    assert "## Quality Readiness Gates" in md
    assert "## Evidence Completeness" in md
    assert "## Regression Summary" in md
    assert "NEW" in md

    text = format_run_report_text(report)
    assert "Quality Readiness Gates:" in text
    assert "missing evidence: orders::test_pass_then_fail" in text

    # Inconclusive readiness when all tests are skipped
    skip_run = RunRecord(
        run_id="run_skip",
        project_name="shop",
        engines=["api"],
        status=RunStatus.PASSED,
        trace_id=trace_id,
        total_events=1,
        skipped_events=1,
    )
    skip_report = build_run_report(
        skip_run,
        [
            EventSchemaV1(
                run_id="run_skip",
                trace_id=trace_id,
                engine_name="api",
                layer=LayerType.API,
                suite_name="s",
                test_case="only_skip",
                status=EventStatus.SKIPPED,
            )
        ],
    )
    assert skip_report.quality_readiness is not None
    assert skip_report.quality_readiness.status == "inconclusive"

    # Historical trends: skipped excluded from executed_pass_rate, chronological order, confidence
    from pathlib import Path

    assert isinstance(tmp_path, Path)
    store = SQLiteStore(tmp_path / "test.db")
    try:
        store.initialize()
        store.create_run(base_run)
        store.save_events(base_events)
        store.create_run(target_run)
        store.save_events(target_events)
        trends = compute_quality_trends(store, limit=10)
        assert trends.total_runs == 2
        assert trends.history_confidence == "low"
        assert [p.run_id for p in trends.recent_runs] == ["run_base", "run_target"]
        assert trends.executed_events == 4
        assert trends.skipped_events == 2
        assert trends.executed_pass_rate == 0.5
        assert trends.layer_executed_pass_rates["api"] == 0.5
    finally:
        store.close()
