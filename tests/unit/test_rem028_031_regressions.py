"""Regression tests for REM-028, REM-029, REM-030, and REM-031."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from qamesh.core.events import (
    EventSchemaV1,
    EventStatus,
    LayerType,
    new_trace_id,
)
from qamesh.core.reporting import (
    ReleaseGatePolicy,
    analyze_performance_domain,
    build_requirements_traceability,
    compute_retry_analytics,
    evaluate_release_gates,
)


def test_rem028_partial_performance_profile_metrics_not_single_profile() -> None:
    tid = new_trace_id()
    p_with = EventSchemaV1(
        run_id="r1",
        trace_id=tid,
        engine_name="k6",
        layer=LayerType.PERFORMANCE,
        suite_name="load",
        test_case="smoke",
        status=EventStatus.PASSED,
        metrics={"http_req_duration_p95": 150.0, "http_reqs_rate": 80.0},
    )
    p_missing = EventSchemaV1(
        run_id="r1",
        trace_id=tid,
        engine_name="k6",
        layer=LayerType.PERFORMANCE,
        suite_name="load",
        test_case="soak",
        status=EventStatus.PASSED,
        metrics={},
    )
    baseline_single = EventSchemaV1(
        run_id="b1",
        trace_id=tid,
        engine_name="k6",
        layer=LayerType.PERFORMANCE,
        suite_name="load",
        test_case="smoke",
        status=EventStatus.PASSED,
        metrics={"http_req_duration_p95": 100.0, "http_reqs_rate": 90.0},
    )

    perf = analyze_performance_domain([p_with, p_missing], baseline_events=[baseline_single])
    assert perf is not None
    assert perf.profiles_count == 2
    assert perf.p95_profiles_reporting == 1
    assert perf.rps_profiles_reporting == 1
    assert perf.partial_metrics is True
    assert perf.percentile_aggregation_basis == "max_of_profile_summaries"
    assert perf.rps_aggregation_basis == "unmerged_multiple_profiles"
    assert "partial: 1/2" in perf.percentile_aggregation_note
    # Baseline delta MUST NOT fire when current run has multiple profiles
    assert perf.p95_delta_ms is None
    assert perf.rps_delta is None


def test_rem029_mandatory_missing_domain_gates_return_inconclusive() -> None:
    tid = new_trace_id()
    only_api_pass = [
        EventSchemaV1(
            run_id="r1",
            trace_id=tid,
            engine_name="api",
            layer=LayerType.API,
            suite_name="s",
            test_case="health",
            status=EventStatus.PASSED,
        )
    ]

    # Optional domains omitted -> GO
    optional_res = evaluate_release_gates(only_api_pass)
    assert optional_res.decision == "GO"

    # Mandatory perf + a11y + reliability missing -> INCONCLUSIVE
    req_pol = ReleaseGatePolicy(
        require_performance=True,
        require_accessibility=True,
        require_reliability=True,
        min_reliability_index=80.0,
    )
    res = evaluate_release_gates(only_api_pass, policy=req_pol)
    assert res.decision == "INCONCLUSIVE"
    by_id = {g.gate_id: g for g in res.gates}
    assert by_id["perf_regression"].status == "inconclusive"
    assert by_id["perf_regression"].blocking is True
    assert by_id["a11y_critical"].status == "inconclusive"
    assert by_id["a11y_critical"].blocking is True
    assert by_id["reliability_index"].status == "inconclusive"
    assert by_id["reliability_index"].blocking is True


def test_rem030_warn_outcomes_are_executed_and_not_skipped() -> None:
    tid = new_trace_id()
    events = [
        EventSchemaV1(
            run_id="r1",
            trace_id=tid,
            engine_name="api",
            layer=LayerType.API,
            suite_name="s",
            test_case="t_warn_only",
            status=EventStatus.WARN,
            tags=["req:R-WARN"],
        ),
        EventSchemaV1(
            run_id="r1",
            trace_id=tid,
            engine_name="api",
            layer=LayerType.API,
            suite_name="s",
            test_case="t_pass_w",
            status=EventStatus.PASSED,
            tags=["req:R-PASS-WARN"],
        ),
        EventSchemaV1(
            run_id="r1",
            trace_id=tid,
            engine_name="api",
            layer=LayerType.API,
            suite_name="s",
            test_case="t_warn_w",
            status=EventStatus.WARN,
            tags=["req:R-PASS-WARN"],
        ),
        EventSchemaV1(
            run_id="r1",
            trace_id=tid,
            engine_name="api",
            layer=LayerType.API,
            suite_name="s",
            test_case="t_fail_w",
            status=EventStatus.FAILED,
            tags=["req:R-FAIL-WARN"],
        ),
        EventSchemaV1(
            run_id="r1",
            trace_id=tid,
            engine_name="api",
            layer=LayerType.API,
            suite_name="s",
            test_case="t_warn_fw",
            status=EventStatus.WARN,
            tags=["req:R-FAIL-WARN"],
        ),
        EventSchemaV1(
            run_id="r1",
            trace_id=tid,
            engine_name="api",
            layer=LayerType.API,
            suite_name="s",
            test_case="t_skip_s",
            status=EventStatus.SKIPPED,
            tags=["req:R-SKIP-WARN"],
        ),
        EventSchemaV1(
            run_id="r1",
            trace_id=tid,
            engine_name="api",
            layer=LayerType.API,
            suite_name="s",
            test_case="t_warn_s",
            status=EventStatus.WARN,
            tags=["req:R-SKIP-WARN"],
        ),
    ]

    rt = build_requirements_traceability(events)
    by_req = {e.requirement_id: e for e in rt.entries}
    assert by_req["R-WARN"].status == "warning"
    assert by_req["R-PASS-WARN"].status == "warning"
    assert by_req["R-FAIL-WARN"].status == "failing"
    assert by_req["R-SKIP-WARN"].status == "warning"
    assert rt.executed_count == 4
    assert rt.warning_count == 3
    assert rt.failing_count == 1
    assert rt.skipped_only_count == 0
    assert rt.verified_count == 0
    assert rt.verified_coverage_pct == 0.0
    assert rt.linked_coverage_pct == 100.0


def test_rem031_retry_identity_distinguishes_invocations_shards_and_params() -> None:
    tid = new_trace_id()
    t0 = datetime(2026, 3, 1, 10, 0, 0, tzinfo=UTC)

    events = [
        # Two distinct parameterized invocations via metadata.nodeid
        EventSchemaV1(
            event_id="p1",
            run_id="r1",
            trace_id=tid,
            engine_name="playwright",
            layer=LayerType.WEB,
            suite_name="s",
            test_case="test_login",
            status=EventStatus.PASSED,
            metadata={"nodeid": "tests/test_login.py::test_login[chrome]"},
            started_at=t0,
            ended_at=t0 + timedelta(seconds=1),
        ),
        EventSchemaV1(
            event_id="p2",
            run_id="r1",
            trace_id=tid,
            engine_name="playwright",
            layer=LayerType.WEB,
            suite_name="s",
            test_case="test_login",
            status=EventStatus.PASSED,
            metadata={"nodeid": "tests/test_login.py::test_login[firefox]"},
            started_at=t0,
            ended_at=t0 + timedelta(seconds=1),
        ),
        # Two shards with identical test_case
        EventSchemaV1(
            event_id="sh1",
            run_id="r1",
            trace_id=tid,
            engine_name="api",
            layer=LayerType.API,
            suite_name="s",
            test_case="dup_test",
            status=EventStatus.PASSED,
            metadata={"shard_id": "1/2"},
            started_at=t0,
            ended_at=t0 + timedelta(seconds=1),
        ),
        EventSchemaV1(
            event_id="sh2",
            run_id="r1",
            trace_id=tid,
            engine_name="api",
            layer=LayerType.API,
            suite_name="s",
            test_case="dup_test",
            status=EventStatus.FAILED,
            metadata={"shard_id": "2/2"},
            started_at=t0,
            ended_at=t0 + timedelta(seconds=1),
        ),
        # Normal retry in single invocation_id
        EventSchemaV1(
            event_id="inv1_a1",
            run_id="r1",
            trace_id=tid,
            engine_name="api",
            layer=LayerType.API,
            suite_name="s",
            test_case="flaky_endpoint",
            status=EventStatus.FAILED,
            metadata={"invocation_id": "inv-42", "attempt": 1},
            started_at=t0,
            ended_at=t0 + timedelta(seconds=1),
        ),
        EventSchemaV1(
            event_id="inv1_a2",
            run_id="r1",
            trace_id=tid,
            engine_name="api",
            layer=LayerType.API,
            suite_name="s",
            test_case="flaky_endpoint",
            status=EventStatus.PASSED,
            metadata={"invocation_id": "inv-42", "attempt": 2},
            started_at=t0 + timedelta(seconds=2),
            ended_at=t0 + timedelta(seconds=3),
        ),
    ]

    ra = compute_retry_analytics(events)
    assert ra.total_executed == 5
    assert ra.total_attempts == 6
    assert ra.first_attempt_passed == 3
    assert ra.first_attempt_failed == 2
    assert ra.passed_on_retry == 1
    assert ra.failed_all_attempts == 1
