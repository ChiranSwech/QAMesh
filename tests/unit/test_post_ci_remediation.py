"""Post-CI remediation tests for P1 performance gate evidence and P2 UI transparency."""

from __future__ import annotations

from qamesh.core.events import (
    EventSchemaV1,
    EventStatus,
    LayerType,
    RunRecord,
    RunStatus,
    new_trace_id,
)
from qamesh.core.reporting import (
    ReleaseGatePolicy,
    build_domain_intelligence,
    build_run_report,
    evaluate_release_gates,
    format_run_report_html,
)


def _api_pass(tid: str) -> EventSchemaV1:
    return EventSchemaV1(
        run_id="r1",
        trace_id=tid,
        engine_name="api",
        layer=LayerType.API,
        suite_name="s",
        test_case="health",
        status=EventStatus.PASSED,
    )


def test_p1_default_policy_incomplete_perf_evidence_never_passes() -> None:
    tid = new_trace_id()
    api_ev = _api_pass(tid)

    # 1. Default policy with no perf events -> optional domain omitted -> GO
    res_none = evaluate_release_gates(
        [api_ev],
        domain_intelligence=build_domain_intelligence([api_ev]),
    )
    assert res_none.decision == "GO"
    assert not any(g.gate_id == "perf_regression" for g in res_none.gates)

    # 2. Default policy with perf event missing p95 -> INCONCLUSIVE (not false PASS!)
    perf_no_p95 = EventSchemaV1(
        run_id="r1",
        trace_id=tid,
        engine_name="k6",
        layer=LayerType.PERFORMANCE,
        suite_name="load",
        test_case="smoke",
        status=EventStatus.PASSED,
        metrics={"http_reqs_rate": 100.0},
    )
    res_no_p95 = evaluate_release_gates(
        [api_ev, perf_no_p95],
        domain_intelligence=build_domain_intelligence([api_ev, perf_no_p95]),
    )
    gate_no_p95 = next(g for g in res_no_p95.gates if g.gate_id == "perf_regression")
    assert gate_no_p95.status == "inconclusive"
    assert gate_no_p95.blocking is False

    # 3. Complete p95 with missing optional RPS and avg_ms -> PASS
    perf_p95_only = EventSchemaV1(
        run_id="r1",
        trace_id=tid,
        engine_name="k6",
        layer=LayerType.PERFORMANCE,
        suite_name="load",
        test_case="smoke",
        status=EventStatus.PASSED,
        metrics={"http_req_duration_p95": 120.0},
    )
    res_p95_only = evaluate_release_gates(
        [api_ev, perf_p95_only],
        domain_intelligence=build_domain_intelligence([api_ev, perf_p95_only]),
    )
    gate_p95_only = next(g for g in res_p95_only.gates if g.gate_id == "perf_regression")
    assert gate_p95_only.status == "pass"

    # 4. Partial p95 across 2 profiles with default policy -> INCONCLUSIVE
    p2_missing = EventSchemaV1(
        run_id="r1",
        trace_id=tid,
        engine_name="k6",
        layer=LayerType.PERFORMANCE,
        suite_name="load",
        test_case="soak",
        status=EventStatus.PASSED,
        metrics={},
    )
    res_partial = evaluate_release_gates(
        [api_ev, perf_p95_only, p2_missing],
        domain_intelligence=build_domain_intelligence([api_ev, perf_p95_only, p2_missing]),
    )
    gate_partial = next(g for g in res_partial.gates if g.gate_id == "perf_regression")
    assert gate_partial.status == "inconclusive"

    # 5. Confirmed regression (SLA failed) -> FAIL / NO_GO
    perf_fail = EventSchemaV1(
        run_id="r1",
        trace_id=tid,
        engine_name="k6",
        layer=LayerType.PERFORMANCE,
        suite_name="load",
        test_case="spike",
        status=EventStatus.FAILED,
        metrics={"http_req_duration_p95": 950.0},
    )
    res_fail = evaluate_release_gates(
        [api_ev, perf_fail],
        domain_intelligence=build_domain_intelligence([api_ev, perf_fail]),
    )
    assert res_fail.decision == "NO_GO"

    # 6. Regression checking disabled and not required -> gate omitted
    res_off = evaluate_release_gates(
        [api_ev, perf_no_p95],
        policy=ReleaseGatePolicy(block_on_perf_regression=False, require_performance=False),
        domain_intelligence=build_domain_intelligence([api_ev, perf_no_p95]),
    )
    assert not any(g.gate_id == "perf_regression" for g in res_off.gates)


def test_p2_standalone_html_includes_aggregation_basis_labels() -> None:
    tid = new_trace_id()
    p1 = EventSchemaV1(
        run_id="r_ui",
        trace_id=tid,
        engine_name="k6",
        layer=LayerType.PERFORMANCE,
        suite_name="load",
        test_case="p1",
        status=EventStatus.PASSED,
        metrics={
            "http_req_duration_avg": 40.0,
            "http_req_duration_p95": 110.0,
            "http_reqs_rate": 50.0,
            "http_req_failed_rate": 0.01,
        },
    )
    p2 = EventSchemaV1(
        run_id="r_ui",
        trace_id=tid,
        engine_name="k6",
        layer=LayerType.PERFORMANCE,
        suite_name="load",
        test_case="p2",
        status=EventStatus.PASSED,
        metrics={
            "http_req_duration_avg": 80.0,
            "http_req_duration_p95": 280.0,
            "http_reqs_rate": 120.0,
            "http_req_failed_rate": 0.02,
        },
    )
    run = RunRecord(
        run_id="r_ui",
        project_name="ui",
        engines=["k6"],
        status=RunStatus.PASSED,
        trace_id=tid,
        total_events=2,
        passed_events=2,
    )
    rep = build_run_report(run, [p1, p2])
    html = format_run_report_html(rep, [p1, p2])
    assert "mean_of_profile_avgs" in html
    assert "max_of_profile_error_rates" in html
    assert "max_of_profile_summaries" in html
    assert "unmerged_multiple_profiles" in html
