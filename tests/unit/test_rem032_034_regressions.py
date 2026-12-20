"""Regression tests for REM-032, REM-033, and REM-034."""

from __future__ import annotations

from datetime import UTC, datetime

from qamesh.core.events import EventSchemaV1, EventStatus, LayerType, new_trace_id
from qamesh.core.reporting import (
    ReleaseGatePolicy,
    analyze_performance_domain,
    build_domain_intelligence,
    compute_retry_analytics,
    evaluate_release_gates,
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


def test_rem032_mandatory_performance_gate_always_created_and_checks_completeness() -> None:
    tid = new_trace_id()
    api_ev = _api_pass(tid)

    # 1. Mandatory perf with no events -> INCONCLUSIVE
    r_none = evaluate_release_gates(
        [api_ev],
        policy=ReleaseGatePolicy(require_performance=True, block_on_perf_regression=False),
        domain_intelligence=build_domain_intelligence([api_ev]),
    )
    assert r_none.decision == "INCONCLUSIVE"
    assert any(g.gate_id == "perf_regression" and g.status == "inconclusive" for g in r_none.gates)

    # 2. Mandatory perf with events but missing p95 -> INCONCLUSIVE
    perf_no_p95 = EventSchemaV1(
        run_id="r1",
        trace_id=tid,
        engine_name="k6",
        layer=LayerType.PERFORMANCE,
        suite_name="load",
        test_case="smoke",
        status=EventStatus.PASSED,
        metrics={},
    )
    r_no_p95 = evaluate_release_gates(
        [api_ev, perf_no_p95],
        policy=ReleaseGatePolicy(require_performance=True, block_on_perf_regression=False),
        domain_intelligence=build_domain_intelligence([api_ev, perf_no_p95]),
    )
    assert r_no_p95.decision == "INCONCLUSIVE"

    # 3. Mandatory perf with partial profile metrics -> INCONCLUSIVE
    p_full = EventSchemaV1(
        run_id="r1",
        trace_id=tid,
        engine_name="k6",
        layer=LayerType.PERFORMANCE,
        suite_name="load",
        test_case="p1",
        status=EventStatus.PASSED,
        metrics={"http_req_duration_p95": 100.0},
    )
    p_part = EventSchemaV1(
        run_id="r1",
        trace_id=tid,
        engine_name="k6",
        layer=LayerType.PERFORMANCE,
        suite_name="load",
        test_case="p2",
        status=EventStatus.PASSED,
        metrics={},
    )
    r_partial = evaluate_release_gates(
        [api_ev, p_full, p_part],
        policy=ReleaseGatePolicy(require_performance=True, block_on_perf_regression=True),
        domain_intelligence=build_domain_intelligence([api_ev, p_full, p_part]),
    )
    assert r_partial.decision == "INCONCLUSIVE"

    # 4. Mandatory perf with block_on_perf_regression=False and complete data -> GO
    r_ok = evaluate_release_gates(
        [api_ev, p_full],
        policy=ReleaseGatePolicy(require_performance=True, block_on_perf_regression=False),
        domain_intelligence=build_domain_intelligence([api_ev, p_full]),
    )
    assert r_ok.decision == "GO"
    assert any(g.gate_id == "perf_regression" and g.status == "pass" for g in r_ok.gates)


def test_rem032_accessibility_missing_vs_measured_zero_vs_violation() -> None:
    tid = new_trace_id()
    api_ev = _api_pass(tid)

    # Missing critical count metric must NOT silently pass as zero
    a11y_missing = EventSchemaV1(
        run_id="r1",
        trace_id=tid,
        engine_name="accessibility",
        layer=LayerType.ACCESSIBILITY,
        suite_name="wcag",
        test_case="home",
        status=EventStatus.PASSED,
        metrics={"violations": 0},
    )
    r_missing = evaluate_release_gates(
        [api_ev, a11y_missing],
        policy=ReleaseGatePolicy(require_accessibility=True),
        domain_intelligence=build_domain_intelligence([api_ev, a11y_missing]),
    )
    assert r_missing.decision == "INCONCLUSIVE"
    g_miss = next(g for g in r_missing.gates if g.gate_id == "a11y_critical")
    assert g_miss.status == "inconclusive"
    assert g_miss.blocking is True

    # Explicitly measured zero -> GO
    a11y_zero = EventSchemaV1(
        run_id="r1",
        trace_id=tid,
        engine_name="accessibility",
        layer=LayerType.ACCESSIBILITY,
        suite_name="wcag",
        test_case="home",
        status=EventStatus.PASSED,
        metrics={"violations": 0, "critical": 0},
    )
    r_zero = evaluate_release_gates(
        [api_ev, a11y_zero],
        policy=ReleaseGatePolicy(require_accessibility=True),
        domain_intelligence=build_domain_intelligence([api_ev, a11y_zero]),
    )
    assert r_zero.decision == "GO"

    # Measured critical violation takes precedence (NO_GO even if perf gate is inconclusive)
    a11y_crit = EventSchemaV1(
        run_id="r1",
        trace_id=tid,
        engine_name="accessibility",
        layer=LayerType.ACCESSIBILITY,
        suite_name="wcag",
        test_case="home",
        status=EventStatus.PASSED,
        metrics={"violations": 1, "critical": 1},
    )
    r_fail = evaluate_release_gates(
        [api_ev, a11y_crit],
        policy=ReleaseGatePolicy(require_accessibility=True, require_performance=True),
        domain_intelligence=build_domain_intelligence([api_ev, a11y_crit]),
    )
    assert r_fail.decision == "NO_GO"


def test_rem033_performance_summary_basis_fields() -> None:
    tid = new_trace_id()
    p1 = EventSchemaV1(
        run_id="r1",
        trace_id=tid,
        engine_name="k6",
        layer=LayerType.PERFORMANCE,
        suite_name="load",
        test_case="p1",
        status=EventStatus.PASSED,
        metrics={
            "http_req_duration_avg": 50.0,
            "http_req_duration_p95": 120.0,
            "http_reqs_rate": 40.0,
            "http_req_failed_rate": 0.01,
        },
    )
    p2 = EventSchemaV1(
        run_id="r1",
        trace_id=tid,
        engine_name="k6",
        layer=LayerType.PERFORMANCE,
        suite_name="load",
        test_case="p2",
        status=EventStatus.PASSED,
        metrics={
            "http_req_duration_avg": 90.0,
            "http_req_duration_p95": 300.0,
            "http_reqs_rate": 100.0,
            "http_req_failed_rate": 0.03,
        },
    )
    perf = analyze_performance_domain([p1, p2])
    assert perf is not None
    assert perf.avg_latency_basis == "mean_of_profile_avgs"
    assert perf.error_rate_basis == "max_of_profile_error_rates"
    assert perf.percentile_aggregation_basis == "max_of_profile_summaries"
    assert perf.rps_aggregation_basis == "unmerged_multiple_profiles"
    assert perf.avg_ms == 70.0
    assert perf.error_rate == 0.03
    assert perf.p95_ms == 300.0
    assert perf.rps == 100.0


def test_rem034_adapter_style_retry_identity_with_identical_timestamps() -> None:
    tid = new_trace_id()
    ts = datetime(2026, 4, 1, 12, 0, 0, tzinfo=UTC)
    events = [
        # Playwright / Mobilewright retry across two device profiles (identical timestamps)
        EventSchemaV1(
            event_id="mob_android_1",
            run_id="r_mob",
            trace_id=tid,
            engine_name="mobile",
            layer=LayerType.MOBILE,
            suite_name="checkout",
            test_case="buy_flow",
            status=EventStatus.FAILED,
            started_at=ts,
            ended_at=ts,
            device_info={"profile_name": "pixel_android"},
            metadata={"attempt": 1},
        ),
        EventSchemaV1(
            event_id="mob_android_2",
            run_id="r_mob",
            trace_id=tid,
            engine_name="mobile",
            layer=LayerType.MOBILE,
            suite_name="checkout",
            test_case="buy_flow",
            status=EventStatus.PASSED,
            started_at=ts,
            ended_at=ts,
            device_info={"profile_name": "pixel_android"},
            metadata={"attempt": 2},
        ),
        EventSchemaV1(
            event_id="mob_ios_1",
            run_id="r_mob",
            trace_id=tid,
            engine_name="mobile",
            layer=LayerType.MOBILE,
            suite_name="checkout",
            test_case="buy_flow",
            status=EventStatus.PASSED,
            started_at=ts,
            ended_at=ts,
            device_info={"profile_name": "iphone_ios"},
            metadata={"attempt": 1},
        ),
        # Pytest plugin parameterized nodeids
        EventSchemaV1(
            event_id="py_a",
            run_id="r_mob",
            trace_id=tid,
            engine_name="api",
            layer=LayerType.API,
            suite_name="tests_api",
            test_case="test_order",
            status=EventStatus.PASSED,
            started_at=ts,
            ended_at=ts,
            metadata={"nodeid": "tests_api/test_orders.py::test_order[SAVE10]"},
        ),
        EventSchemaV1(
            event_id="py_b",
            run_id="r_mob",
            trace_id=tid,
            engine_name="api",
            layer=LayerType.API,
            suite_name="tests_api",
            test_case="test_order",
            status=EventStatus.PASSED,
            started_at=ts,
            ended_at=ts,
            metadata={"nodeid": "tests_api/test_orders.py::test_order[SAVE20]"},
        ),
    ]
    ra = compute_retry_analytics(events)
    assert ra.total_executed == 4
    assert ra.total_attempts == 5
    assert ra.first_attempt_passed == 3
    assert ra.first_attempt_failed == 1
    assert ra.passed_on_retry == 1
    assert ra.retry_recovery_rate_pct == 100.0
