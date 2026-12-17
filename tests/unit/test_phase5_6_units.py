"""Unit tests for Phase 5 (k6, AI Evals) and Phase 6 (Exploration, Visual QA, Healing)."""

from __future__ import annotations

import base64
from pathlib import Path

from qamesh.core.config import QAMeshConfig
from qamesh.core.discovery import identify_test_gaps
from qamesh.core.events import EventSchemaV1, EventStatus, LayerType
from qamesh.core.storage import SQLiteStore
from qamesh.engines.evals import (
    EvalCaseSpec,
    evaluate_deterministic_cases,
    normalize_deepeval_payload,
    normalize_promptfoo_payload,
    normalize_ragas_payload,
)
from qamesh.engines.explore import (
    CapturedExplorationStep,
    DOMCandidate,
    ExplorationTrace,
    compare_png_screenshots,
    compile_trace_to_pytest,
    compile_trace_to_yaml,
    propose_non_silent_healing,
    read_png_dimensions,
)
from qamesh.engines.k6 import (
    K6SLAThreshold,
    evaluate_k6_sla_gates,
    extract_k6_metrics,
    extract_k6_native_threshold_failures,
    summarize_k6_timeseries,
)

_PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def test_k6_parsers_and_sla_gate_evaluation(tmp_path: Path) -> None:
    summary = {
        "metrics": {
            "http_req_duration": {"values": {"avg": 24.5, "p(95)": 142.0, "p(99)": 220.0}},
            "http_req_failed": {"values": {"rate": 0.02}},
            "checks": {"values": {"rate": 0.99}},
        }
    }
    metrics = extract_k6_metrics(summary)
    assert metrics["http_req_duration_p95"] == 142.0
    assert metrics["http_req_failed_rate"] == 0.02

    ndjson = tmp_path / "timeseries.ndjson"
    ndjson.write_text(
        "\n".join(
            [
                '{"type":"Point","metric":"http_req_duration","data":{"value":20.0}}',
                '{"type":"Point","metric":"http_req_duration","data":{"value":40.0}}',
                '{"type":"Metric","metric":"http_req_duration","data":{}}',
            ]
        ),
        encoding="utf-8",
    )
    ts = summarize_k6_timeseries(ndjson)
    assert ts["point_count"] == 2
    assert ts["metrics"]["http_req_duration"]["avg"] == 30.0

    violations = evaluate_k6_sla_gates(
        metrics,
        [
            K6SLAThreshold(metric="http_req_duration_p95", op="lte", target=100.0),
            K6SLAThreshold(metric="checks_rate", op="gte", target=0.95),
        ],
    )
    assert len(violations) == 1
    assert violations[0]["metric"] == "http_req_duration_p95"

    # Real k6 CLI --summary-export payload: top-level Rate 'value' + boolean thresholds
    real_k6_summary = {
        "metrics": {
            "http_req_duration": {"p(95)": 4.2, "thresholds": {"p(95)<500": False}},
            "http_req_failed": {
                "passes": 0,
                "fails": 200,
                "value": 0.0,
                "thresholds": {"rate<0.05": False},
            },
            "iteration_duration": {"p(95)": 12.5, "thresholds": {"p(95)<5": True}},
        }
    }
    real_metrics = extract_k6_metrics(real_k6_summary)
    assert real_metrics["http_req_failed_value"] == 0.0
    assert real_metrics["http_req_failed_rate"] == 0.0
    assert (
        evaluate_k6_sla_gates(
            real_metrics,
            [K6SLAThreshold(metric="http_req_failed_rate", op="lte", target=0.05)],
        )
        == []
    )
    native_failures = extract_k6_native_threshold_failures(real_k6_summary)
    assert native_failures == ["iteration_duration: threshold 'p(95)<5' failed"]


def test_evals_normalizers_across_deepeval_ragas_promptfoo_and_deterministic() -> None:
    deepeval_recs = normalize_deepeval_payload(
        {
            "testCases": [
                {
                    "name": "summary_case",
                    "success": True,
                    "runDuration": 0.25,
                    "metricsData": [
                        {
                            "name": "AnswerRelevancy",
                            "score": 0.92,
                            "threshold": 0.7,
                            "success": True,
                        }
                    ],
                }
            ]
        }
    )
    assert len(deepeval_recs) == 1
    assert deepeval_recs[0].framework == "deepeval"
    assert deepeval_recs[0].overall_score == 0.92

    ragas_recs = normalize_ragas_payload(
        {"scores": [{"name": "ragas_q1", "faithfulness": 0.95, "answer_relevancy": 0.85}]}
    )
    assert len(ragas_recs) == 1
    assert ragas_recs[0].passed is True
    assert ragas_recs[0].overall_score == 0.9

    promptfoo_recs = normalize_promptfoo_payload(
        {
            "results": {
                "results": [
                    {
                        "testCase": {"description": "json_schema_eval"},
                        "latencyMs": 120.0,
                        "cost": 0.002,
                        "provider": {"id": "openai:gpt-4o-mini"},
                        "gradingResult": {
                            "pass": False,
                            "score": 0.2,
                            "componentResults": [
                                {"pass": False, "score": 0.2, "assertion": {"type": "is-json"}}
                            ],
                        },
                    }
                ]
            }
        }
    )
    assert len(promptfoo_recs) == 1
    assert promptfoo_recs[0].passed is False
    assert promptfoo_recs[0].model_name == "openai:gpt-4o-mini"

    det_recs = evaluate_deterministic_cases(
        [
            EvalCaseSpec(
                name="grounded_match",
                prompt="Explain QAMesh trace correlation",
                actual_output="QAMesh propagates traceparent across web and api layers",
                expected_output="QAMesh propagates traceparent across web and api layers",
                retrieval_context=["QAMesh propagates traceparent across web and api layers"],
            )
        ]
    )
    assert det_recs[0].passed is True
    assert det_recs[0].overall_score >= 0.8


def test_visual_png_compare_healing_compiler_and_test_gaps(tmp_path: Path) -> None:
    assert read_png_dimensions(_PNG_1X1) == (1, 1)
    baseline = tmp_path / "base.png"
    baseline.write_bytes(_PNG_1X1)
    cmp_ok = compare_png_screenshots(_PNG_1X1, baseline)
    assert cmp_ok["identical"] is True
    assert cmp_ok["diff_ratio"] == 0.0

    broken = CapturedExplorationStep(
        step_index=2,
        persona="shopper",
        url_before="http://localhost/checkout",
        url_after="http://localhost/checkout",
        action="click",
        selector="#legacy-checkout",
        fallback_selectors=[
            '[data-testid="submit-action"]',
            'button:has-text("Continue Checkout")',
        ],
        element_text="Continue Checkout",
        element_tag="button",
        bbox={"left": 16, "top": 120, "width": 120, "height": 44},
    )
    cand = DOMCandidate(
        selector='[data-testid="submit-action"]',
        fallback_selectors=['[data-testid="submit-action"]', "#renamed-checkout-v2"],
        tag="button",
        text="Continue Checkout",
        data_testid="submit-action",
        element_id="renamed-checkout-v2",
        bbox={"left": 20, "top": 122, "width": 120, "height": 44},
    )
    proposal = propose_non_silent_healing(
        broken_step=broken,
        candidates=[cand],
        target_test="tests/test_checkout.py",
    )
    assert proposal is not None
    assert proposal.original_failure_preserved is True
    assert proposal.status == "pending_approval"
    assert proposal.proposed_selector == '[data-testid="submit-action"]'
    assert "- selector: '#legacy-checkout'" in proposal.patch_diff

    trace = ExplorationTrace(
        target_url="http://localhost/explore-home",
        persona="power_user",
        device_info={"viewport_width": 1280, "viewport_height": 720},
        visited_urls=["http://localhost/explore-home", "http://localhost/explore-details"],
        steps=[broken],
    )
    py_draft = compile_trace_to_pytest(trace)
    yaml_draft = compile_trace_to_yaml(trace)
    assert "def test_explored_power_user(" in py_draft
    assert "#fallback" not in py_draft
    assert "fallback selectors:" in py_draft
    assert "scenarios:" in yaml_draft

    cfg = QAMeshConfig.model_validate(
        {
            "version": "1",
            "engines": {
                "api": {
                    "enabled": True,
                    "options": {
                        "requests": [
                            {"name": "tested_ep", "url": "/tested"},
                            {"name": "untested_ep", "url": "/missing"},
                        ]
                    },
                }
            },
        }
    )
    store = SQLiteStore(tmp_path / "gaps.db")
    store.initialize()
    try:
        from qamesh.core.events import RunRecord, RunStatus

        run = RunRecord(
            run_id="r1",
            project_name="p",
            engines=["api"],
            status=RunStatus.PASSED,
            total_events=1,
            passed_events=1,
        )
        store.create_run(run)
        store.save_events(
            [
                EventSchemaV1(
                    run_id="r1",
                    trace_id=run.trace_id,
                    engine_name="api",
                    layer=LayerType.API,
                    suite_name="default",
                    test_case="tested_ep",
                    status=EventStatus.PASSED,
                    metadata={"url": "http://localhost/tested"},
                )
            ]
        )
        gaps = identify_test_gaps(config=cfg, store=store, root_dir=tmp_path)
        assert gaps["covered_count"] == 1
        assert gaps["gap_count"] == 1
        assert gaps["untested_routes"][0]["route"] == "/missing"
    finally:
        store.close()
