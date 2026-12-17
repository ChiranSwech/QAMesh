"""Parsers and SLA threshold evaluators for k6 summary and time-series exports."""

from __future__ import annotations

import json
import operator
from collections import defaultdict
from pathlib import Path
from typing import Any

from qamesh.engines.k6.models import K6SLAThreshold

_COMPARISONS = {
    "lt": operator.lt,
    "lte": operator.le,
    "gt": operator.gt,
    "gte": operator.ge,
    "eq": operator.eq,
}


def _normalize_stat_suffix(stat_name: str) -> str:
    cleaned = stat_name.strip().lower()
    if cleaned.startswith("p(") and cleaned.endswith(")"):
        return f"p{cleaned[2:-1].replace('.', '_')}"
    return cleaned.replace(".", "_")


def extract_k6_metrics(summary_payload: dict[str, Any]) -> dict[str, float]:
    """Flatten Grafana k6 `--summary-export` JSON into numeric QAMesh metrics."""
    raw_metrics = summary_payload.get("metrics")
    if not isinstance(raw_metrics, dict):
        return {}

    flattened: dict[str, float] = {}
    for metric_name, raw_body in raw_metrics.items():
        if not isinstance(raw_body, dict):
            continue
        raw_values = raw_body.get("values")
        values_dict: dict[str, Any] = raw_values if isinstance(raw_values, dict) else raw_body
        for stat_key, stat_val in values_dict.items():
            if stat_key in {"thresholds", "type", "contains", "tainted"}:
                continue
            if isinstance(stat_val, bool) or not isinstance(stat_val, (int, float)):
                continue
            suffix = _normalize_stat_suffix(str(stat_key))
            flattened[f"{metric_name}_{suffix}"] = round(float(stat_val), 4)
        # Real Grafana k6 --summary-export reports Rate metrics (passes/fails) under 'value'
        # instead of 'rate'; expose a matching *_rate alias unless 'rate' is already present.
        if (
            isinstance(values_dict.get("value"), (int, float))
            and not isinstance(values_dict.get("value"), bool)
            and ("passes" in values_dict or "fails" in values_dict)
            and f"{metric_name}_rate" not in flattened
        ):
            flattened[f"{metric_name}_rate"] = round(float(values_dict["value"]), 4)

    return flattened


def extract_k6_native_threshold_failures(summary_payload: dict[str, Any]) -> list[str]:
    """Inspect native k6 `thresholds` maps inside `--summary-export` JSON for `ok: false`."""
    raw_metrics = summary_payload.get("metrics")
    if not isinstance(raw_metrics, dict):
        return []

    failures: list[str] = []
    for metric_name, raw_body in raw_metrics.items():
        if not isinstance(raw_body, dict):
            continue
        thresholds = raw_body.get("thresholds")
        if not isinstance(thresholds, dict):
            continue
        for expr, status in thresholds.items():
            # k6 --summary-export uses boolean isFailed (true = violated, false = passed),
            # whereas handleSummary/custom payloads may use {"ok": false}.
            if status is True or (isinstance(status, dict) and status.get("ok") is False):
                failures.append(f"{metric_name}: threshold '{expr}' failed")
    return failures


def summarize_k6_timeseries(ndjson_path: Path, *, max_lines: int = 20000) -> dict[str, Any]:
    """Aggregate Grafana k6 NDJSON time-series stream (`--out json=...`) safely."""
    if not ndjson_path.is_file():
        return {"point_count": 0, "metrics": {}}

    sums: dict[str, float] = defaultdict(float)
    counts: dict[str, int] = defaultdict(int)
    mins: dict[str, float] = {}
    maxs: dict[str, float] = {}
    point_count = 0

    with ndjson_path.open("r", encoding="utf-8", errors="replace") as handle:
        for idx, line in enumerate(handle):
            if idx >= max_lines:
                break
            text = line.strip()
            if not text:
                continue
            try:
                rec = json.loads(text)
            except json.JSONDecodeError:
                continue
            if not isinstance(rec, dict) or rec.get("type") != "Point":
                continue
            metric = str(rec.get("metric") or "")
            data = rec.get("data")
            if not metric or not isinstance(data, dict):
                continue
            val = data.get("value")
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                continue
            fval = float(val)
            point_count += 1
            sums[metric] += fval
            counts[metric] += 1
            mins[metric] = fval if metric not in mins else min(mins[metric], fval)
            maxs[metric] = fval if metric not in maxs else max(maxs[metric], fval)

    summary_metrics: dict[str, Any] = {}
    for metric, cnt in sorted(counts.items()):
        summary_metrics[metric] = {
            "samples": cnt,
            "min": round(mins[metric], 4),
            "max": round(maxs[metric], 4),
            "avg": round(sums[metric] / cnt, 4) if cnt else 0.0,
        }

    return {"point_count": point_count, "metrics": summary_metrics}


def evaluate_k6_sla_gates(
    metrics: dict[str, float],
    thresholds: list[K6SLAThreshold],
) -> list[dict[str, Any]]:
    """Verify QAMesh SLA threshold definitions against extracted k6 metrics."""
    violations: list[dict[str, Any]] = []
    for gate in thresholds:
        actual = metrics.get(gate.metric)
        if actual is None and gate.metric.endswith("_rate"):
            actual = metrics.get(f"{gate.metric[:-5]}_value")
        elif actual is None and gate.metric.endswith("_value"):
            actual = metrics.get(f"{gate.metric[:-6]}_rate")
        if actual is None:
            violations.append(
                {
                    "metric": gate.metric,
                    "op": gate.op,
                    "target": gate.target,
                    "actual": None,
                    "message": f"Required k6 metric '{gate.metric}' missing from summary export",
                }
            )
            continue
        cmp_fn = _COMPARISONS[gate.op]
        if not cmp_fn(actual, gate.target):
            violations.append(
                {
                    "metric": gate.metric,
                    "op": gate.op,
                    "target": gate.target,
                    "actual": actual,
                    "message": (
                        gate.description
                        or (
                            f"SLA gate failed: {gate.metric}={actual} "
                            f"(expected {gate.op} {gate.target})"
                        )
                    ),
                }
            )
    return violations
