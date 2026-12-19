"""P0 regression tests for reporting accuracy, confidence, and boundary cases."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from qamesh.core.events import (
    EventSchemaV1,
    EventStatus,
    ExecutionError,
    LayerType,
    RunRecord,
    RunStatus,
    new_span_id,
    new_trace_id,
)
from qamesh.core.reporting import (
    build_regression_summary,
    compute_quality_trends,
    compute_retry_analytics,
    correlate_root_causes,
    evaluate_release_gates,
)
from qamesh.core.storage import SQLiteStore


def test_zero_test_and_all_skipped_release_gates_are_inconclusive() -> None:
    empty = evaluate_release_gates([])
    assert empty.decision == "INCONCLUSIVE"
    assert empty.blocking_failures == 0
    assert all(g.status == "inconclusive" for g in empty.gates if g.blocking)

    tid = new_trace_id()
    only_skip = [
        EventSchemaV1(
            run_id="r_skip",
            trace_id=tid,
            engine_name="api",
            layer=LayerType.API,
            suite_name="s",
            test_case="t_skip",
            status=EventStatus.SKIPPED,
        )
    ]
    skipped = evaluate_release_gates(only_skip)
    assert skipped.decision == "INCONCLUSIVE"
    assert skipped.blocking_failures == 0


def test_retry_analytics_deduplicates_event_id_and_separates_warn() -> None:
    tid = new_trace_id()
    ev_pass = EventSchemaV1(
        event_id="dup_1",
        run_id="r1",
        trace_id=tid,
        engine_name="api",
        layer=LayerType.API,
        suite_name="s",
        test_case="t1",
        status=EventStatus.PASSED,
    )
    ev_warn = EventSchemaV1(
        run_id="r1",
        trace_id=tid,
        engine_name="api",
        layer=LayerType.API,
        suite_name="s",
        test_case="t_warn",
        status=EventStatus.WARN,
    )
    analytics = compute_retry_analytics([ev_pass, ev_pass, ev_warn])
    assert analytics.total_executed == 2
    assert analytics.first_attempt_passed == 1
    assert analytics.warn_count == 1
    assert analytics.passed_on_retry == 0
    assert analytics.first_pass_yield_pct == 50.0


def test_regression_summary_deduplicates_and_uses_actual_events() -> None:
    tid = new_trace_id()
    t0 = datetime(2026, 2, 1, 10, 0, 0, tzinfo=UTC)
    # Intentionally stale RunRecord counts to prove event list takes precedence
    base_run = RunRecord(
        run_id="b",
        project_name="p",
        engines=["api"],
        status=RunStatus.PASSED,
        trace_id=tid,
        total_events=99,
        passed_events=99,
    )
    tgt_run = RunRecord(
        run_id="t",
        project_name="p",
        engines=["api"],
        status=RunStatus.PASSED,
        trace_id=tid,
        total_events=99,
        passed_events=0,
    )
    base_ev = EventSchemaV1(
        event_id="e_base",
        run_id="b",
        trace_id=tid,
        engine_name="api",
        layer=LayerType.API,
        suite_name="s",
        test_case="t1",
        status=EventStatus.PASSED,
        started_at=t0,
        ended_at=t0 + timedelta(milliseconds=10),
        duration_ms=10.0,
    )
    tgt_ev_fail = EventSchemaV1(
        event_id="e_retry_1",
        run_id="t",
        trace_id=tid,
        engine_name="api",
        layer=LayerType.API,
        suite_name="s",
        test_case="t1",
        status=EventStatus.FAILED,
        started_at=t0 + timedelta(seconds=1),
        ended_at=t0 + timedelta(seconds=2),
        duration_ms=100.0,
    )
    tgt_ev_pass = EventSchemaV1(
        event_id="e_retry_2",
        run_id="t",
        trace_id=tid,
        engine_name="api",
        layer=LayerType.API,
        suite_name="s",
        test_case="t1",
        status=EventStatus.PASSED,
        started_at=t0 + timedelta(seconds=3),
        ended_at=t0 + timedelta(seconds=4),
        duration_ms=100.0,
    )
    reg = build_regression_summary(
        base_run,
        [base_ev],
        tgt_run,
        [tgt_ev_pass, tgt_ev_fail, tgt_ev_pass],
    )
    assert reg.new_regressions == []
    assert reg.pass_rate_delta == 0.0


def test_trends_exclude_interrupted_and_running_runs(tmp_path: Path) -> None:
    tid = new_trace_id()
    t0 = datetime(2026, 2, 1, 10, 0, 0, tzinfo=UTC)
    store = SQLiteStore(tmp_path / "trends.db")
    try:
        store.initialize()
        for idx, (rid, status, passed, failed, dur) in enumerate(
            [
                ("r1", RunStatus.PASSED, 10, 0, 100.0),
                ("r2", RunStatus.INTERRUPTED, 0, 5, 9999.0),
                ("r3", RunStatus.PASSED, 10, 0, 200.0),
            ]
        ):
            store.create_run(
                RunRecord(
                    run_id=rid,
                    project_name="p",
                    engines=["api"],
                    status=status,
                    trace_id=tid,
                    started_at=t0 + timedelta(minutes=idx),
                    ended_at=t0 + timedelta(minutes=idx, seconds=1),
                    duration_ms=dur,
                    total_events=passed + failed,
                    passed_events=passed,
                    failed_events=failed,
                )
            )
        trends = compute_quality_trends(store, limit=10)
        assert trends.total_runs == 3
        assert trends.excluded_incomplete_runs == 1
        assert trends.executed_pass_rate == 1.0
        assert trends.average_duration_ms == 150.0
        assert trends.history_confidence == "low"
        assert "Excluded 1 incomplete/interrupted run(s)" in trends.history_note
    finally:
        store.close()


def test_root_cause_confidence_requires_parent_span_or_traceparent_echo() -> None:
    tid = new_trace_id()
    err = ExecutionError(error_type="HTTPError", message="500")
    api_span = new_span_id()

    # Unconfirmed: shared trace_id only -> medium (probable)
    unconfirmed = correlate_root_causes(
        [
            EventSchemaV1(
                run_id="r",
                trace_id=tid,
                span_id=api_span,
                engine_name="api",
                layer=LayerType.API,
                suite_name="s",
                test_case="api_call",
                status=EventStatus.FAILED,
                error=err,
            ),
            EventSchemaV1(
                run_id="r",
                trace_id=tid,
                span_id=new_span_id(),
                engine_name="playwright",
                layer=LayerType.WEB,
                suite_name="s",
                test_case="ui_click",
                status=EventStatus.FAILED,
                error=err,
            ),
        ]
    )
    assert unconfirmed[0].confidence == "medium"
    assert "Probable correlation" in unconfirmed[0].explanation

    # Confirmed: parent_span_id links failing spans -> high
    confirmed = correlate_root_causes(
        [
            EventSchemaV1(
                run_id="r",
                trace_id=tid,
                span_id=api_span,
                engine_name="api",
                layer=LayerType.API,
                suite_name="s",
                test_case="api_call",
                status=EventStatus.FAILED,
                error=err,
            ),
            EventSchemaV1(
                run_id="r",
                trace_id=tid,
                span_id=new_span_id(),
                parent_span_id=api_span,
                engine_name="playwright",
                layer=LayerType.WEB,
                suite_name="s",
                test_case="ui_click",
                status=EventStatus.FAILED,
                error=err,
            ),
        ]
    )
    assert confirmed[0].confidence == "high"
    assert "Confirmed" in confirmed[0].explanation
