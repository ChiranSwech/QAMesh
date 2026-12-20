"""Framework normalizers converting DeepEval, Ragas, and Promptfoo outputs into EvalResult."""

from __future__ import annotations

import re
from collections import Counter
from typing import Any, Literal

from qamesh.engines.evals.models import EvalCaseSpec, EvalMetricScore, EvalResultRecord

_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


def _token_f1(actual: str, expected: str) -> float:
    a_tokens = _tokenize(actual)
    e_tokens = _tokenize(expected)
    if not a_tokens and not e_tokens:
        return 1.0
    if not a_tokens or not e_tokens:
        return 0.0
    common = sum((Counter(a_tokens) & Counter(e_tokens)).values())
    if common == 0:
        return 0.0
    precision = common / len(a_tokens)
    recall = common / len(e_tokens)
    return round((2.0 * precision * recall) / (precision + recall), 4)


def _context_groundedness(actual: str, contexts: list[str]) -> float:
    a_tokens = set(_tokenize(actual))
    if not a_tokens:
        return 0.0
    ctx_tokens: set[str] = set()
    for ctx in contexts:
        ctx_tokens.update(_tokenize(ctx))
    if not ctx_tokens:
        return 0.0
    overlap = len(a_tokens & ctx_tokens)
    return round(overlap / len(a_tokens), 4)


def normalize_deepeval_payload(
    payload: dict[str, Any] | list[Any],
    *,
    default_threshold: float = 0.7,
) -> list[EvalResultRecord]:
    """Normalize DeepEval JSON report (`testCases` / list) into EvalResultRecord items."""
    raw_cases: list[Any]
    if isinstance(payload, dict):
        raw_cases = list(payload.get("testCases") or payload.get("test_cases") or [])
    else:
        raw_cases = list(payload)

    records: list[EvalResultRecord] = []
    for idx, raw in enumerate(raw_cases, start=1):
        if not isinstance(raw, dict):
            continue
        case_name = str(raw.get("name") or f"deepeval_case_{idx}")
        metrics_data = list(raw.get("metricsData") or raw.get("metrics_data") or [])
        scores: list[EvalMetricScore] = []
        for m in metrics_data:
            if not isinstance(m, dict):
                continue
            m_name = str(m.get("name") or "metric")
            raw_score = m.get("score")
            m_score = (
                float(raw_score)
                if isinstance(raw_score, (int, float)) and not isinstance(raw_score, bool)
                else 0.0
            )
            raw_thresh = m.get("threshold")
            m_thresh = (
                float(raw_thresh)
                if isinstance(raw_thresh, (int, float)) and not isinstance(raw_thresh, bool)
                else default_threshold
            )
            m_passed = (
                bool(m["success"]) if isinstance(m.get("success"), bool) else (m_score >= m_thresh)
            )
            scores.append(
                EvalMetricScore(
                    metric_name=m_name,
                    score=round(m_score, 4),
                    threshold=m_thresh,
                    passed=m_passed,
                    reason=str(m["reason"]) if m.get("reason") else None,
                )
            )
        overall = round(sum(s.score for s in scores) / len(scores), 4) if scores else 0.0
        case_success = raw.get("success")
        passed = (
            bool(case_success)
            if case_success is not None
            else (bool(scores) and all(s.passed for s in scores))
        )
        records.append(
            EvalResultRecord(
                framework="deepeval",
                case_name=case_name,
                evaluation_mode="report_import",
                overall_score=overall,
                passed=passed,
                metrics=scores,
                latency_ms=(
                    float(raw["runDuration"]) * 1000.0
                    if isinstance(raw.get("runDuration"), (int, float))
                    and not isinstance(raw.get("runDuration"), bool)
                    else None
                ),
                prompt=str(raw["input"]) if raw.get("input") not in (None, "") else None,
                actual_output=(
                    str(raw["actualOutput"]) if raw.get("actualOutput") not in (None, "") else None
                ),
                expected_output=(
                    str(raw["expectedOutput"])
                    if raw.get("expectedOutput") not in (None, "")
                    else None
                ),
                metadata={"retrieval_context": raw.get("retrievalContext")},
            )
        )
    return records


def normalize_ragas_payload(
    payload: dict[str, Any] | list[Any],
    *,
    default_threshold: float = 0.7,
) -> list[EvalResultRecord]:
    """Normalize Ragas evaluation dict/list output into EvalResultRecord items."""
    rows: list[Any]
    if isinstance(payload, dict):
        if isinstance(payload.get("scores"), list):
            rows = list(payload["scores"])
        elif isinstance(payload.get("results"), list):
            rows = list(payload["results"])
        else:
            rows = [payload]
    else:
        rows = list(payload)

    ignored_keys = {
        "name",
        "case_name",
        "question",
        "user_input",
        "answer",
        "response",
        "ground_truth",
        "reference",
        "contexts",
        "retrieved_contexts",
        "metadata",
    }

    records: list[EvalResultRecord] = []
    for idx, raw in enumerate(rows, start=1):
        if not isinstance(raw, dict):
            continue
        case_name = str(raw.get("name") or raw.get("case_name") or f"ragas_row_{idx}")
        scores: list[EvalMetricScore] = []
        for key, val in raw.items():
            if key in ignored_keys or isinstance(val, bool) or not isinstance(val, (int, float)):
                continue
            fval = round(float(val), 4)
            scores.append(
                EvalMetricScore(
                    metric_name=str(key),
                    score=fval,
                    threshold=default_threshold,
                    passed=fval >= default_threshold,
                )
            )
        overall = round(sum(s.score for s in scores) / len(scores), 4) if scores else 0.0
        passed = bool(scores) and all(s.passed for s in scores)
        records.append(
            EvalResultRecord(
                framework="ragas",
                case_name=case_name,
                evaluation_mode="report_import",
                overall_score=overall,
                passed=passed,
                metrics=scores,
                prompt=str(raw.get("question") or raw.get("user_input") or "") or None,
                actual_output=str(raw.get("answer") or raw.get("response") or "") or None,
                expected_output=str(raw.get("ground_truth") or raw.get("reference") or "") or None,
            )
        )
    return records


def normalize_promptfoo_payload(
    payload: dict[str, Any] | list[Any],
    *,
    default_threshold: float = 0.7,
    evaluation_mode: Literal["report_import", "promptfoo_cli"] = "report_import",
) -> list[EvalResultRecord]:
    """Normalize Promptfoo JSON report (`--output report.json`) into EvalResultRecord items."""
    if isinstance(payload, list):
        items = list(payload)
    else:
        outer = payload.get("results")
        if isinstance(outer, dict) and isinstance(outer.get("results"), list):
            items = list(outer["results"])
        elif isinstance(outer, list):
            items = list(outer)
        else:
            items = []

    records: list[EvalResultRecord] = []
    for idx, raw in enumerate(items, start=1):
        if not isinstance(raw, dict):
            continue
        raw_grading = raw.get("gradingResult")
        grading: dict[str, Any] = raw_grading if isinstance(raw_grading, dict) else {}
        raw_comps = grading.get("componentResults")
        components: list[Any] = raw_comps if isinstance(raw_comps, list) else []
        scores: list[EvalMetricScore] = []
        for c_idx, comp in enumerate(components, start=1):
            if not isinstance(comp, dict):
                continue
            raw_assert = comp.get("assertion")
            assertion: dict[str, Any] = raw_assert if isinstance(raw_assert, dict) else {}
            metric_name = str(
                assertion.get("type") or assertion.get("metric") or f"assertion_{c_idx}"
            )
            raw_c_score = comp.get("score")
            c_score = (
                float(raw_c_score)
                if isinstance(raw_c_score, (int, float)) and not isinstance(raw_c_score, bool)
                else 0.0
            )
            c_pass = (
                bool(comp["pass"])
                if isinstance(comp.get("pass"), bool)
                else (c_score >= default_threshold)
            )
            scores.append(
                EvalMetricScore(
                    metric_name=metric_name,
                    score=round(c_score, 4),
                    threshold=None,
                    passed=c_pass,
                    reason=str(comp["reason"]) if comp.get("reason") else None,
                )
            )

        overall_raw = (
            grading.get("score") if grading.get("score") is not None else raw.get("score", 0.0)
        )
        overall = (
            round(float(overall_raw), 4)
            if isinstance(overall_raw, (int, float)) and not isinstance(overall_raw, bool)
            else 0.0
        )
        explicit_pass: bool | None = None
        if isinstance(grading.get("pass"), bool):
            explicit_pass = grading["pass"]
        elif isinstance(raw.get("success"), bool):
            explicit_pass = raw["success"]

        if not scores:
            scores.append(
                EvalMetricScore(
                    metric_name="promptfoo_overall",
                    score=overall,
                    threshold=default_threshold,
                    passed=(
                        explicit_pass
                        if explicit_pass is not None
                        else (overall >= default_threshold)
                    ),
                    reason=str(grading["reason"]) if grading.get("reason") else None,
                )
            )
        passed = (
            explicit_pass
            if explicit_pass is not None
            else (all(s.passed for s in scores) and overall >= default_threshold)
        )

        raw_test_case = raw.get("testCase")
        test_case: dict[str, Any] = raw_test_case if isinstance(raw_test_case, dict) else {}
        desc = test_case.get("description") or raw.get("description") or f"promptfoo_case_{idx}"
        raw_prompt_obj = raw.get("prompt")
        prompt_obj: dict[str, Any] = raw_prompt_obj if isinstance(raw_prompt_obj, dict) else {}
        raw_resp_obj = raw.get("response")
        resp_obj: dict[str, Any] = raw_resp_obj if isinstance(raw_resp_obj, dict) else {}
        raw_prov_obj = raw.get("provider")
        provider_obj: dict[str, Any] = raw_prov_obj if isinstance(raw_prov_obj, dict) else {}

        records.append(
            EvalResultRecord(
                framework="promptfoo",
                case_name=str(desc),
                evaluation_mode=evaluation_mode,
                overall_score=overall,
                passed=passed,
                metrics=scores,
                latency_ms=(
                    float(raw["latencyMs"])
                    if isinstance(raw.get("latencyMs"), (int, float))
                    else None
                ),
                cost_usd=(
                    float(raw["cost"]) if isinstance(raw.get("cost"), (int, float)) else None
                ),
                model_name=str(provider_obj.get("id") or "") or None,
                prompt=str(prompt_obj.get("raw") or raw.get("prompt") or "") or None,
                actual_output=str(resp_obj.get("output") or "") or None,
                metadata={"vars": raw.get("vars")},
            )
        )
    return records


def evaluate_deterministic_cases(
    cases: list[EvalCaseSpec],
    *,
    default_threshold: float = 0.7,
) -> list[EvalResultRecord]:
    """Evaluate offline EvalCaseSpec assertions deterministically without LLM API calls."""
    records: list[EvalResultRecord] = []
    for case in cases:
        thresh = case.min_score if case.min_score is not None else default_threshold
        scores: list[EvalMetricScore] = []

        for m_name, m_val in case.metrics.items():
            fval = round(float(m_val), 4)
            scores.append(
                EvalMetricScore(
                    metric_name=m_name,
                    score=fval,
                    threshold=thresh,
                    passed=fval >= thresh,
                )
            )

        if case.actual_output is not None and case.expected_output is not None:
            f1 = _token_f1(case.actual_output, case.expected_output)
            scores.append(
                EvalMetricScore(
                    metric_name="token_f1",
                    score=f1,
                    threshold=thresh,
                    passed=f1 >= thresh,
                )
            )

        if case.actual_output is not None and case.retrieval_context:
            grounded = _context_groundedness(case.actual_output, case.retrieval_context)
            scores.append(
                EvalMetricScore(
                    metric_name="context_groundedness",
                    score=grounded,
                    threshold=thresh,
                    passed=grounded >= thresh,
                )
            )

        if not scores:
            exact = (
                1.0
                if (case.actual_output is not None and case.actual_output == case.expected_output)
                else 0.0
            )
            scores.append(
                EvalMetricScore(
                    metric_name="exact_match",
                    score=exact,
                    threshold=thresh,
                    passed=exact >= thresh,
                )
            )

        overall = round(sum(s.score for s in scores) / len(scores), 4)
        passed = all(s.passed for s in scores) and overall >= thresh
        records.append(
            EvalResultRecord(
                framework=case.framework,
                case_name=case.name,
                evaluation_mode="deterministic",
                overall_score=overall,
                passed=passed,
                metrics=scores,
                model_name=case.model_name,
                prompt=case.prompt,
                actual_output=case.actual_output,
                expected_output=case.expected_output,
            )
        )
    return records
