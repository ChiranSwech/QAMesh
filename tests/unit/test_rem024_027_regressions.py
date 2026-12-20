"""Regression tests for REM-024, REM-025, REM-026, and REM-027."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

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
    analyze_performance_domain,
    build_requirements_traceability,
    build_run_report,
    compute_retry_analytics,
)


def test_rem024_retry_analytics_groups_attempts_into_logical_executions() -> None:
    tid = new_trace_id()
    t0 = datetime(2026, 3, 1, 10, 0, 0, tzinfo=UTC)

    events = [
        # Test A in run r1: fails on attempt 1, passes on retry -> 1 logical execution!
        EventSchemaV1(
            event_id="a_att_1",
            run_id="r1",
            trace_id=tid,
            engine_name="playwright",
            layer=LayerType.WEB,
            suite_name="checkout",
            test_case="test_a",
            status=EventStatus.FAILED,
            started_at=t0,
            ended_at=t0 + timedelta(seconds=1),
            metadata={"attempt": 1},
        ),
        EventSchemaV1(
            event_id="a_att_2",
            run_id="r1",
            trace_id=tid,
            engine_name="playwright",
            layer=LayerType.WEB,
            suite_name="checkout",
            test_case="test_a",
            status=EventStatus.PASSED,
            started_at=t0 + timedelta(seconds=2),
            ended_at=t0 + timedelta(seconds=3),
            metadata={"attempt": 2},
        ),
        # Duplicate of a_att_2 must be ignored
        EventSchemaV1(
            event_id="a_att_2",
            run_id="r1",
            trace_id=tid,
            engine_name="playwright",
            layer=LayerType.WEB,
            suite_name="checkout",
            test_case="test_a",
            status=EventStatus.PASSED,
            started_at=t0 + timedelta(seconds=2),
            ended_at=t0 + timedelta(seconds=3),
            metadata={"attempt": 2},
        ),
        # Test B in run r1: fails across retries (interrupted)
        EventSchemaV1(
            event_id="b_att_1",
            run_id="r1",
            trace_id=tid,
            engine_name="playwright",
            layer=LayerType.WEB,
            suite_name="checkout",
            test_case="test_b",
            status=EventStatus.FAILED,
            started_at=t0,
            ended_at=t0 + timedelta(seconds=1),
            metadata={"retry": 0},
        ),
        EventSchemaV1(
            event_id="b_att_2",
            run_id="r1",
            trace_id=tid,
            engine_name="playwright",
            layer=LayerType.WEB,
            suite_name="checkout",
            test_case="test_b",
            status=EventStatus.FAILED,
            started_at=t0 + timedelta(seconds=2),
            ended_at=t0 + timedelta(seconds=3),
            metadata={"retry": 1, "interrupted": True},
        ),
        # Test A in run r2: separate independent logical execution that passed cleanly
        EventSchemaV1(
            event_id="a_r2_att_1",
            run_id="r2",
            trace_id=tid,
            engine_name="playwright",
            layer=LayerType.WEB,
            suite_name="checkout",
            test_case="test_a",
            status=EventStatus.PASSED,
            started_at=t0 + timedelta(minutes=5),
            ended_at=t0 + timedelta(minutes=5, seconds=1),
        ),
    ]

    ra = compute_retry_analytics(events)
    assert ra.total_executed == 3
    assert ra.total_attempts == 5
    assert ra.first_attempt_passed == 1
    assert ra.first_attempt_failed == 2
    assert ra.passed_on_retry == 1
    assert ra.failed_all_attempts == 1
    assert ra.interrupted_retry_count == 1
    assert ra.first_pass_yield_pct == 33.3
    assert ra.eventual_pass_rate_pct == 66.7
    assert ra.first_attempt_failure_rate_pct == 66.7
    assert ra.eventual_failure_rate_pct == 33.3
    assert ra.retry_recovery_rate_pct == 50.0


def test_rem025_requirements_coverage_separates_linked_and_verified() -> None:
    tid = new_trace_id()
    events = [
        # REQ-PASS: passed -> verified
        EventSchemaV1(
            run_id="r1",
            trace_id=tid,
            engine_name="api",
            layer=LayerType.API,
            suite_name="s",
            test_case="t_pass",
            status=EventStatus.PASSED,
            tags=["req:REQ-PASS"],
        ),
        # REQ-SKIP: only skipped -> linked, NOT executed, NOT verified
        EventSchemaV1(
            run_id="r1",
            trace_id=tid,
            engine_name="api",
            layer=LayerType.API,
            suite_name="s",
            test_case="t_skip",
            status=EventStatus.SKIPPED,
            tags=["req:REQ-SKIP"],
        ),
        # REQ-MIXED: one pass + one fail -> failing, NOT verified
        EventSchemaV1(
            run_id="r1",
            trace_id=tid,
            engine_name="api",
            layer=LayerType.API,
            suite_name="s",
            test_case="t_mix_1",
            status=EventStatus.PASSED,
            tags=["req:REQ-MIXED"],
        ),
        EventSchemaV1(
            run_id="r1",
            trace_id=tid,
            engine_name="api",
            layer=LayerType.API,
            suite_name="s",
            test_case="t_mix_2",
            status=EventStatus.FAILED,
            tags=["req:REQ-MIXED"],
        ),
    ]

    rt = build_requirements_traceability(
        events,
        expected_requirements=["REQ-PASS", "REQ-SKIP", "REQ-MIXED", "REQ-NONE"],
    )
    assert rt.total_requirements == 4
    assert rt.linked_count == 3
    assert rt.executed_count == 2
    assert rt.verified_count == 1
    assert rt.failing_count == 1
    assert rt.skipped_only_count == 1
    assert rt.uncovered_count == 1
    assert rt.linked_coverage_pct == 75.0
    assert rt.verified_coverage_pct == 25.0
    assert rt.coverage_pct == 25.0


def test_rem026_performance_percentiles_do_not_falsely_average_p95_or_sum_rps() -> None:
    tid = new_trace_id()
    p1 = EventSchemaV1(
        run_id="r1",
        trace_id=tid,
        engine_name="k6",
        layer=LayerType.PERFORMANCE,
        suite_name="load",
        test_case="smoke",
        status=EventStatus.PASSED,
        metrics={"http_req_duration_p95": 100.0, "http_reqs_rate": 50.0},
    )
    p2 = EventSchemaV1(
        run_id="r1",
        trace_id=tid,
        engine_name="k6",
        layer=LayerType.PERFORMANCE,
        suite_name="load",
        test_case="spike",
        status=EventStatus.PASSED,
        metrics={"http_req_duration_p95": 400.0, "http_reqs_rate": 200.0},
    )

    perf = analyze_performance_domain([p1, p2], baseline_events=[p1, p2])
    assert perf is not None
    assert len(perf.profiles) == 2
    assert perf.percentile_aggregation_basis == "max_of_profile_summaries"
    assert perf.p95_ms == 400.0
    assert perf.mean_of_profile_p95_ms == 250.0
    assert perf.rps_aggregation_basis == "unmerged_multiple_profiles"
    assert perf.rps == 200.0  # NOT falsely summed to 250.0
    assert "max of profile p95" in perf.percentile_aggregation_note


def test_rem027_canonical_release_readiness_matches_across_all_surfaces() -> None:
    tid = new_trace_id()
    events = [
        EventSchemaV1(
            run_id="r1",
            trace_id=tid,
            engine_name="api",
            layer=LayerType.API,
            suite_name="s",
            test_case=f"pass_{i}",
            status=EventStatus.PASSED,
        )
        for i in range(9)
    ]
    events.append(
        EventSchemaV1(
            run_id="r1",
            trace_id=tid,
            engine_name="api",
            layer=LayerType.API,
            suite_name="s",
            test_case="fail_1",
            status=EventStatus.FAILED,
        )
    )
    run = RunRecord(
        run_id="r1",
        project_name="shop",
        engines=["api"],
        status=RunStatus.FAILED,
        trace_id=tid,
        total_events=10,
        passed_events=9,
        failed_events=1,
    )

    # Relaxed policy permits 90% pass rate and 1 failure -> ALL surfaces MUST agree
    policy = ReleaseGatePolicy(min_executed_pass_rate=0.90, max_failures=1)
    report = build_run_report(run, events, release_policy=policy)
    assert report.decision_support is not None
    assert report.quality_readiness is not None
    assert report.executive_summary is not None
    assert report.decision_support.release_decision.decision == "GO_WITH_CONDITIONS"
    assert report.quality_readiness.status == "ready_with_warnings"
    assert report.executive_summary.readiness_status == "ready_with_warnings"

    # Strict default policy -> ALL surfaces MUST agree (not_ready / NO_GO)
    strict = build_run_report(run, events)
    assert strict.decision_support is not None
    assert strict.quality_readiness is not None
    assert strict.executive_summary is not None
    assert strict.decision_support.release_decision.decision == "NO_GO"
    assert strict.quality_readiness.status == "not_ready"
    assert strict.executive_summary.readiness_status == "not_ready"
