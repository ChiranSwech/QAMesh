"""Unit tests for Phase 3 Domain Intelligence analytics."""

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
    build_domain_intelligence,
    build_run_report,
    format_run_report_markdown,
)


def test_phase3_domain_intelligence_with_baseline() -> None:
    tid = new_trace_id()
    baseline = [
        EventSchemaV1(
            run_id="b1",
            trace_id=tid,
            engine_name="k6",
            layer=LayerType.PERFORMANCE,
            suite_name="load",
            test_case="smoke",
            status=EventStatus.PASSED,
            metrics={"http_req_duration_p95": 100.0, "http_reqs_rate": 50.0},
        ),
        EventSchemaV1(
            run_id="b1",
            trace_id=tid,
            engine_name="accessibility",
            layer=LayerType.ACCESSIBILITY,
            suite_name="wcag",
            test_case="home",
            status=EventStatus.FAILED,
            metrics={"violations": 4, "critical": 1, "serious": 2},
        ),
        EventSchemaV1(
            run_id="b1",
            trace_id=tid,
            engine_name="evals",
            layer=LayerType.AI_EVAL,
            suite_name="rag",
            test_case="q1",
            status=EventStatus.PASSED,
            metrics={"score": 0.70, "cost_usd": 0.02, "total_tokens": 500},
        ),
    ]

    current = [
        EventSchemaV1(
            run_id="c1",
            trace_id=tid,
            engine_name="api",
            layer=LayerType.API,
            suite_name="orders",
            test_case="post_order",
            status=EventStatus.PASSED,
            duration_ms=120.0,
            metrics={"http_status": 201},
        ),
        EventSchemaV1(
            run_id="c1",
            trace_id=tid,
            engine_name="api",
            layer=LayerType.API,
            suite_name="orders",
            test_case="get_order",
            status=EventStatus.FAILED,
            duration_ms=340.0,
            metadata={"status_code": 500},
        ),
        EventSchemaV1(
            run_id="c1",
            trace_id=tid,
            engine_name="k6",
            layer=LayerType.PERFORMANCE,
            suite_name="load",
            test_case="smoke",
            status=EventStatus.PASSED,
            metrics={
                "http_req_duration_avg": 110.0,
                "http_req_duration_p90": 140.0,
                "http_req_duration_p95": 160.0,
                "http_reqs_rate": 42.0,
                "http_req_failed_rate": 0.01,
            },
        ),
        EventSchemaV1(
            run_id="c1",
            trace_id=tid,
            engine_name="accessibility",
            layer=LayerType.ACCESSIBILITY,
            suite_name="wcag",
            test_case="home",
            status=EventStatus.PASSED,
            metrics={"violations": 1, "critical": 0, "serious": 1, "geometry_issues": 0},
        ),
        EventSchemaV1(
            run_id="c1",
            trace_id=tid,
            engine_name="mobile",
            layer=LayerType.MOBILE,
            suite_name="checkout",
            test_case="buy",
            status=EventStatus.PASSED,
            device_info={
                "profile_name": "pixel_android",
                "platform": "android",
                "os_version": "15",
                "viewport_width": 412,
                "viewport_height": 915,
            },
        ),
        EventSchemaV1(
            run_id="c1",
            trace_id=tid,
            engine_name="mobile",
            layer=LayerType.MOBILE,
            suite_name="checkout",
            test_case="buy",
            status=EventStatus.FAILED,
            device_info={
                "profile_name": "iphone_ios",
                "platform": "ios",
                "os_version": "18",
                "viewport_width": 393,
                "viewport_height": 852,
            },
        ),
        EventSchemaV1(
            run_id="c1",
            trace_id=tid,
            engine_name="evals",
            layer=LayerType.AI_EVAL,
            suite_name="rag",
            test_case="q1",
            status=EventStatus.PASSED,
            metrics={"score": 0.88, "cost_usd": 0.03, "total_tokens": 750},
        ),
    ]

    di = build_domain_intelligence(current, baseline_events=baseline)
    assert di.api is not None
    assert di.api.total_calls == 2
    assert di.api.error_rate_pct == 50.0
    assert di.api.status_code_counts == {"201": 1, "500": 1}

    assert di.performance is not None
    assert di.performance.p95_delta_ms == 60.0
    assert di.performance.regression_detected is True

    assert di.accessibility is not None
    assert di.accessibility.violation_delta == -3
    assert di.accessibility.trend_direction == "improved"

    assert di.device_compatibility is not None
    assert di.device_compatibility.disparity_detected is True

    assert di.ai_eval is not None
    assert di.ai_eval.score_delta == 0.18
    assert di.ai_eval.quality_trend == "improved"
    assert di.ai_eval.total_tokens == 750

    run = RunRecord(
        run_id="c1",
        project_name="shop",
        engines=["api", "k6", "accessibility", "mobile", "evals"],
        status=RunStatus.FAILED,
        trace_id=tid,
        total_events=len(current),
        passed_events=5,
        failed_events=2,
    )
    report = build_run_report(run, current, baseline_run=run, baseline_events=baseline)
    assert report.domain_intelligence is not None
    md = format_run_report_markdown(report)
    assert "## Domain Intelligence" in md
    assert "**API:**" in md
    assert "**Performance:**" in md
    assert "**Accessibility:**" in md
    assert "**Device Compatibility:**" in md
    assert "**AI Evals:**" in md
