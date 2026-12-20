"""Final remediation tests: overall release decision, missing vs zero metrics, UI badges."""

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
        run_id="r_fin",
        trace_id=tid,
        engine_name="api",
        layer=LayerType.API,
        suite_name="s",
        test_case="health",
        status=EventStatus.PASSED,
    )


def test_p1_overall_release_decisions_across_policy_cases() -> None:
    tid = new_trace_id()
    api_ev = _api_pass(tid)

    # 1. Default policy with no perf domain -> GO
    assert (
        evaluate_release_gates(
            [api_ev],
            domain_intelligence=build_domain_intelligence([api_ev]),
        ).decision
        == "GO"
    )

    # 2. Default policy with incomplete p95 -> non-blocking inconclusive gate
    perf_no_p95 = EventSchemaV1(
        run_id="r_fin",
        trace_id=tid,
        engine_name="k6",
        layer=LayerType.PERFORMANCE,
        suite_name="load",
        test_case="smoke",
        status=EventStatus.PASSED,
        metrics={},
    )
    res_def_inc = evaluate_release_gates(
        [api_ev, perf_no_p95],
        domain_intelligence=build_domain_intelligence([api_ev, perf_no_p95]),
    )
    perf_gate = next(g for g in res_def_inc.gates if g.gate_id == "perf_regression")
    assert perf_gate.status == "inconclusive"
    assert perf_gate.blocking is False
    assert res_def_inc.decision == "GO"

    # 3. require_performance=True with incomplete p95 -> INCONCLUSIVE
    res_req_inc = evaluate_release_gates(
        [api_ev, perf_no_p95],
        policy=ReleaseGatePolicy(require_performance=True),
        domain_intelligence=build_domain_intelligence([api_ev, perf_no_p95]),
    )
    assert res_req_inc.decision == "INCONCLUSIVE"

    # 4. Complete p95 with no regression -> GO
    perf_ok = EventSchemaV1(
        run_id="r_fin",
        trace_id=tid,
        engine_name="k6",
        layer=LayerType.PERFORMANCE,
        suite_name="load",
        test_case="smoke",
        status=EventStatus.PASSED,
        metrics={"http_req_duration_p95": 110.0},
    )
    assert (
        evaluate_release_gates(
            [api_ev, perf_ok],
            policy=ReleaseGatePolicy(require_performance=True),
            domain_intelligence=build_domain_intelligence([api_ev, perf_ok]),
        ).decision
        == "GO"
    )

    # 5. Confirmed regression -> NO_GO
    perf_bad = EventSchemaV1(
        run_id="r_fin",
        trace_id=tid,
        engine_name="k6",
        layer=LayerType.PERFORMANCE,
        suite_name="load",
        test_case="spike",
        status=EventStatus.FAILED,
        metrics={"http_req_duration_p95": 900.0},
    )
    assert (
        evaluate_release_gates(
            [api_ev, perf_bad],
            policy=ReleaseGatePolicy(require_performance=True),
            domain_intelligence=build_domain_intelligence([api_ev, perf_bad]),
        ).decision
        == "NO_GO"
    )


def test_p2_missing_metrics_vs_measured_zero_in_model_and_html() -> None:
    tid = new_trace_id()
    perf_missing = EventSchemaV1(
        run_id="r_miss",
        trace_id=tid,
        engine_name="k6",
        layer=LayerType.PERFORMANCE,
        suite_name="load",
        test_case="empty",
        status=EventStatus.PASSED,
        metrics={},
    )
    di_miss = build_domain_intelligence([perf_missing])
    assert di_miss.performance is not None
    assert di_miss.performance.avg_latency_basis == "none"
    assert di_miss.performance.percentile_aggregation_basis == "none"
    assert di_miss.performance.rps_aggregation_basis == "none"
    assert di_miss.performance.error_rate_basis == "none"

    run_miss = RunRecord(
        run_id="r_miss",
        project_name="p",
        engines=["k6"],
        status=RunStatus.PASSED,
        trace_id=tid,
        total_events=1,
        passed_events=1,
    )
    html_miss = format_run_report_html(build_run_report(run_miss, [perf_missing]), [perf_missing])
    assert "INCONCLUSIVE" in html_miss
    assert 'avg_latency_basis":"none"' in html_miss
    assert 'percentile_aggregation_basis":"none"' in html_miss
    assert 'rps_aggregation_basis":"none"' in html_miss
    assert 'error_rate_basis":"none"' in html_miss

    perf_zero = EventSchemaV1(
        run_id="r_zero",
        trace_id=tid,
        engine_name="k6",
        layer=LayerType.PERFORMANCE,
        suite_name="load",
        test_case="measured_zero",
        status=EventStatus.PASSED,
        metrics={
            "http_req_duration_avg": 0.0,
            "http_req_duration_p95": 0.0,
            "http_reqs_rate": 0.0,
            "http_req_failed_rate": 0.0,
        },
    )
    di_zero = build_domain_intelligence([perf_zero])
    assert di_zero.performance is not None
    assert di_zero.performance.avg_latency_basis == "single_profile"
    assert di_zero.performance.percentile_aggregation_basis == "single_profile"
    assert di_zero.performance.rps_aggregation_basis == "single_profile"
    assert di_zero.performance.error_rate_basis == "single_profile"
