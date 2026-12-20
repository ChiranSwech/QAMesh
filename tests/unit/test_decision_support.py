"""Unit tests for Phase 4 Quality Coverage & Decision Support."""

from __future__ import annotations

from qamesh.core.events import (
    EventSchemaV1,
    EventStatus,
    EvidenceKind,
    EvidenceRef,
    ExecutionError,
    LayerType,
    RunRecord,
    RunStatus,
    new_trace_id,
)
from qamesh.core.reporting import (
    ReleaseGatePolicy,
    build_decision_support,
    build_run_report,
    format_run_report_markdown,
)


def test_phase4_traceability_gaps_release_gates_health_and_citations() -> None:
    tid = new_trace_id()
    err = ExecutionError(error_type="AssertionError", message="Payment declined unexpectedly")
    ev_pass = EventSchemaV1(
        run_id="p4",
        trace_id=tid,
        engine_name="api",
        layer=LayerType.API,
        suite_name="auth",
        test_case="login_ok",
        status=EventStatus.PASSED,
        tags=["req:AUTH-1"],
    )
    ev_fail = EventSchemaV1(
        run_id="p4",
        trace_id=tid,
        engine_name="playwright",
        layer=LayerType.WEB,
        suite_name="checkout",
        test_case="pay_card",
        status=EventStatus.FAILED,
        tags=["jira:PAY-9"],
        error=err,
        error_fingerprint="fp_pay",
        evidence=[EvidenceRef(kind=EvidenceKind.SCREENSHOT, path="artifacts/pay.png")],
    )
    ev_skip = EventSchemaV1(
        run_id="p4",
        trace_id=tid,
        engine_name="mobile",
        layer=LayerType.MOBILE,
        suite_name="skipped_suite",
        test_case="ios_smoke",
        status=EventStatus.SKIPPED,
    )
    events = [ev_pass, ev_fail, ev_skip]

    ds = build_decision_support(
        events,
        historical_run_count=6,
        executed_pass_rate=0.5,
        expected_requirements=["AUTH-1", "PAY-9", "SHIP-3"],
        expected_layers=[LayerType.API, LayerType.WEB, LayerType.ACCESSIBILITY],
        release_policy=ReleaseGatePolicy(max_failures=0, min_executed_pass_rate=0.9),
    )

    # Requirements traceability
    rt = ds.requirements_traceability
    assert rt.total_requirements == 3
    assert rt.linked_count == 2
    assert rt.verified_count == 1
    assert rt.failing_count == 1
    assert rt.uncovered_count == 1
    assert rt.linked_coverage_pct == 66.7
    assert rt.verified_coverage_pct == 33.3
    assert rt.coverage_pct == 33.3

    # Coverage gaps
    gap_types = {g.gap_type for g in ds.coverage_gaps.gaps}
    assert {"uncovered_requirement", "missing_layer", "skipped_suite", "unlinked_tests"} <= (
        gap_types
    )

    # Release decision
    assert ds.release_decision.decision == "NO_GO"
    assert ds.release_decision.blocking_failures >= 2

    # Project health
    assert ds.project_health.runs_analyzed == 6
    assert ds.project_health.status == "at_risk"

    # Evidence-cited investigation brief
    assert len(ds.investigation_brief.citations) == 1
    cit = ds.investigation_brief.citations[0]
    assert cit.event_id == ev_fail.event_id
    assert cit.error_fingerprint == "fp_pay"
    assert cit.evidence_paths == ["artifacts/pay.png"]

    # Wired into RunReport & Markdown output
    run = RunRecord(
        run_id="p4",
        project_name="shop",
        engines=["api", "playwright", "mobile"],
        status=RunStatus.FAILED,
        trace_id=tid,
        total_events=3,
        passed_events=1,
        failed_events=1,
        skipped_events=1,
    )
    report = build_run_report(
        run,
        events,
        historical_run_count=6,
        expected_requirements=["AUTH-1", "PAY-9", "SHIP-3"],
        expected_layers=[LayerType.API, LayerType.WEB, LayerType.ACCESSIBILITY],
    )
    assert report.decision_support is not None
    md = format_run_report_markdown(report)
    assert "## Release Decision & Coverage" in md
    assert "`NO_GO`" in md
    assert "### Evidence-Cited Investigation Brief" in md
