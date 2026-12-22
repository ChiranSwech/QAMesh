"""Unit tests for Phase 2 Quality Intelligence analytics."""

from __future__ import annotations

from qamesh.core.events import (
    EventSchemaV1,
    EventStatus,
    ExecutionError,
    LayerType,
    RunRecord,
    RunStatus,
    new_trace_id,
)
from qamesh.core.reporting import (
    analyze_change_impact,
    build_quality_intelligence,
    build_run_report,
    compute_retry_analytics,
    correlate_root_causes,
    format_run_report_markdown,
)


def test_phase2_root_cause_retries_reliability_impact_and_recommendations() -> None:
    from qamesh.core.events import new_span_id

    trace_id = new_trace_id()
    api_span = new_span_id()
    api_err = ExecutionError(error_type="HTTPError", message="500 Internal Server Error")
    web_err = ExecutionError(error_type="AssertionError", message="Order status missing")

    events = [
        EventSchemaV1(
            run_id="r2",
            trace_id=trace_id,
            span_id=api_span,
            engine_name="api",
            layer=LayerType.API,
            suite_name="orders",
            test_case="create_order",
            status=EventStatus.FAILED,
            error=api_err,
            error_fingerprint="fp_500",
        ),
        EventSchemaV1(
            run_id="r2",
            trace_id=trace_id,
            parent_span_id=api_span,
            engine_name="playwright",
            layer=LayerType.WEB,
            suite_name="checkout",
            test_case="ui_checkout",
            status=EventStatus.FAILED,
            error=web_err,
            error_fingerprint="fp_ui",
        ),
        EventSchemaV1(
            run_id="r2",
            trace_id=new_trace_id(),
            engine_name="playwright",
            layer=LayerType.WEB,
            suite_name="home",
            test_case="hero_banner",
            status=EventStatus.PASSED,
            metadata={"retry": 1},
        ),
        EventSchemaV1(
            run_id="r2",
            trace_id=new_trace_id(),
            engine_name="api",
            layer=LayerType.API,
            suite_name="health",
            test_case="ping",
            status=EventStatus.PASSED,
        ),
        EventSchemaV1(
            run_id="r2",
            trace_id=new_trace_id(),
            engine_name="api",
            layer=LayerType.API,
            suite_name="health",
            test_case="skipped_check",
            status=EventStatus.SKIPPED,
        ),
    ]

    # 1. Root-cause correlation detects API -> Web cascade on shared trace_id
    causes = correlate_root_causes(events)
    assert len(causes) == 1
    assert causes[0].correlation_basis == "trace_id"
    assert causes[0].probable_origin_layer == LayerType.API
    assert causes[0].confidence == "high"
    assert set(causes[0].affected_layers) == {LayerType.API, LayerType.WEB}

    # 2. First-attempt vs retry analytics excludes skipped tests
    retries = compute_retry_analytics(events)
    assert retries.total_executed == 4
    assert retries.first_attempt_passed == 1
    assert retries.passed_on_retry == 1
    assert retries.failed_all_attempts == 2
    assert retries.first_pass_yield_pct == 25.0
    assert retries.eventual_pass_rate_pct == 50.0
    assert retries.retried_tests == ["home::hero_banner"]

    # 3. Change impact flags uncovered mobile change
    impact = analyze_change_impact(events, ["src/api/orders.py", "mobile/CheckoutScreen.kt"])
    assert impact[0].covered is True
    assert impact[1].covered is False

    # 4. Full Quality Intelligence bundle + recommendations
    qi = build_quality_intelligence(
        events,
        changed_files=["src/api/orders.py", "mobile/CheckoutScreen.kt"],
    )
    assert 0.0 <= qi.overall_reliability_index <= 100.0
    assert qi.recommendations[0].priority == "critical"
    cats = {r.category for r in qi.recommendations}
    assert {"root_cause", "reliability", "retries", "observability", "coverage"} <= cats

    # 5. Wired into RunReport & Markdown output
    run = RunRecord(
        run_id="r2",
        project_name="shop",
        engines=["api", "playwright"],
        status=RunStatus.FAILED,
        trace_id=trace_id,
        total_events=5,
        passed_events=2,
        failed_events=2,
        skipped_events=1,
    )
    report = build_run_report(
        run,
        events,
        changed_files=["src/api/orders.py", "mobile/CheckoutScreen.kt"],
    )
    assert report.quality_intelligence is not None
    md = format_run_report_markdown(report)
    assert "## Quality Intelligence" in md
    assert "### Root-Cause Correlation" in md
    assert "### Recommended Actions" in md


def test_quality_intelligence_caps_detail_but_keeps_full_run_counts() -> None:
    events = [
        EventSchemaV1(
            run_id="large-intelligence-run",
            trace_id="11111111222222223333333344444444",
            engine_name="dummy",
            layer=LayerType.CORE,
            suite_name="large-suite",
            test_case=f"test_case_{index:03d}",
            status=EventStatus.FAILED,
        )
        for index in range(250)
    ]

    report = build_quality_intelligence(events)

    assert report.test_reliability_limit == 200
    assert report.test_reliability_truncated is True
    assert len(report.test_reliability) == 200
    reliability_recommendation = next(
        item for item in report.recommendations if item.category == "reliability"
    )
    assert "250 unreliable test(s)" in reliability_recommendation.title
