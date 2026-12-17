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
