"""Flakiness intelligence and deterministic risk-based test selection analytics."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from pydantic import Field

from qamesh.core.config.models import QAMeshConfig
from qamesh.core.discovery.project import PlannedStep, create_test_plan, discover_routes
from qamesh.core.events.schema_v1 import (
    EventSchemaV1,
    EventStatus,
    LayerType,
    StrictSchemaModel,
)
from qamesh.core.plugins.registry import PluginRegistry
from qamesh.core.storage.base import RunStore

FlakeClassification = Literal["stable", "flaky", "consistently_failing"]
RiskPriority = Literal["critical", "high", "medium", "low"]

_WORD_RE = re.compile(r"[a-z0-9]{3,}")
_LAYER_HINTS: dict[LayerType, tuple[str, ...]] = {
    LayerType.API: ("api", "endpoint", "route", "schema", "server", "controller", "http"),
    LayerType.WEB: ("web", "ui", "frontend", "page", "component", "browser", "playwright", "css"),
    LayerType.ACCESSIBILITY: (
        "a11y",
        "accessibility",
        "wcag",
        "css",
        "layout",
        "aria",
        "rtl",
        "component",
    ),
    LayerType.MOBILE: ("mobile", "android", "ios", "native", "app", "screen"),
    LayerType.PERFORMANCE: ("perf", "k6", "load", "benchmark", "latency", "throughput"),
    LayerType.AI_EVAL: ("eval", "prompt", "llm", "rag", "agent", "model"),
    LayerType.EXPLORATORY: ("explore", "flow", "checkout", "ui", "web", "visual"),
    LayerType.CORE: ("core", "config", "storage", "runner", "plugin"),
}


class FlakyTestInsight(StrictSchemaModel):
    """Per-test stability and transition metrics computed across chronological runs."""

    test_key: str
    engine_name: str
    layer: LayerType
    suite_name: str
    test_case: str
    total_executions: int = Field(ge=1)
    passed_count: int = Field(ge=0)
    failed_count: int = Field(ge=0)
    error_count: int = Field(ge=0)
    transitions: int = Field(ge=0)
    flake_rate: float = Field(ge=0.0, le=1.0)
    classification: FlakeClassification
    last_status: EventStatus
    last_run_id: str
    fingerprints: list[str] = Field(default_factory=list[str])
    history: list[str] = Field(default_factory=list[str])


class FlakinessReport(StrictSchemaModel):
    """Aggregated flakiness summary across recent persisted runs."""

    runs_analyzed: int = Field(ge=0)
    total_unique_tests: int = Field(ge=0)
    flaky_tests: int = Field(ge=0)
    consistently_failing_tests: int = Field(ge=0)
    stable_tests: int = Field(ge=0)
    insights: list[FlakyTestInsight] = Field(default_factory=list[FlakyTestInsight])


class RiskScoredCandidate(StrictSchemaModel):
    """Ranked candidate test scored by change impact, recent failures, and flakiness."""

    test_key: str
    engine_name: str
    layer: LayerType
    test_filter: str
    risk_score: float = Field(ge=0.0, le=100.0)
    priority: RiskPriority
    reasons: list[str] = Field(default_factory=list[str])
    changed_file_matches: list[str] = Field(default_factory=list[str])
    historical_failure_rate: float = Field(ge=0.0, le=1.0)
    flake_rate: float = Field(ge=0.0, le=1.0)


class RiskSelectionPlan(StrictSchemaModel):
    """Prioritized execution selection output from deterministic risk-based scoring."""

    project_name: str
    changed_files: list[str] = Field(default_factory=list[str])
    total_candidates: int = Field(ge=0)
    selected_count: int = Field(ge=0)
    selected: list[RiskScoredCandidate] = Field(default_factory=list[RiskScoredCandidate])
    recommended_steps: list[PlannedStep] = Field(default_factory=list[PlannedStep])


def compute_flakiness_from_events(
    events: Sequence[EventSchemaV1],
    *,
    runs_analyzed: int = 1,
    engine: str | None = None,
) -> FlakinessReport:
    """Compute canonical chronological flakiness metrics from EventSchemaV1 records."""
    grouped: dict[str, list[EventSchemaV1]] = defaultdict(list)

    for ev in events:
        if engine is not None and ev.engine_name != engine:
            continue
        key = f"{ev.engine_name}::{ev.layer.value}::{ev.suite_name}::{ev.test_case}"
        grouped[key].append(ev)

    insights: list[FlakyTestInsight] = []
    for key, evs in grouped.items():
        passed = sum(1 for e in evs if e.status == EventStatus.PASSED)
        failed = sum(1 for e in evs if e.status == EventStatus.FAILED)
        errored = sum(1 for e in evs if e.status == EventStatus.ERROR)

        # Count flips between passing and non-passing (failed/error) outcomes chronologically.
        binary_seq = [
            1 if e.status == EventStatus.PASSED else 0
            for e in evs
            if e.status not in {EventStatus.SKIPPED, EventStatus.WARN}
        ]
        transitions = sum(
            1 for idx in range(1, len(binary_seq)) if binary_seq[idx] != binary_seq[idx - 1]
        )

        if transitions > 0:
            classification: FlakeClassification = "flaky"
            flake_rate = round(min(1.0, transitions / max(1, len(binary_seq) - 1)), 4)
        elif passed == 0 and (failed + errored) > 0:
            classification = "consistently_failing"
            flake_rate = 0.0
        else:
            classification = "stable"
            flake_rate = 0.0

        fps = sorted({e.error_fingerprint for e in evs if e.error_fingerprint})
        latest = evs[-1]
        insights.append(
            FlakyTestInsight(
                test_key=key,
                engine_name=latest.engine_name,
                layer=latest.layer,
                suite_name=latest.suite_name,
                test_case=latest.test_case,
                total_executions=len(evs),
                passed_count=passed,
                failed_count=failed,
                error_count=errored,
                transitions=transitions,
                flake_rate=flake_rate,
                classification=classification,
                last_status=latest.status,
                last_run_id=latest.run_id,
                fingerprints=fps,
                history=[e.status.value for e in evs[-20:]],
            )
        )

    rank_order = {"flaky": 0, "consistently_failing": 1, "stable": 2}
    insights.sort(
        key=lambda item: (
            rank_order[item.classification],
            -item.flake_rate,
            -item.transitions,
            -(item.failed_count + item.error_count),
            item.test_key,
        )
    )

    return FlakinessReport(
        runs_analyzed=runs_analyzed,
        total_unique_tests=len(insights),
        flaky_tests=sum(1 for i in insights if i.classification == "flaky"),
        consistently_failing_tests=sum(
            1 for i in insights if i.classification == "consistently_failing"
        ),
        stable_tests=sum(1 for i in insights if i.classification == "stable"),
        insights=insights,
    )


def analyze_flakiness(
    store: RunStore,
    *,
    limit: int = 30,
    engine: str | None = None,
) -> FlakinessReport:
    """Compute chronological pass/fail transition scores across recent SQLite runs."""
    store.initialize()
    runs = list(reversed(store.list_runs(limit=limit)))
    chronological_events: list[EventSchemaV1] = []
    for run in runs:
        chronological_events.extend(store.list_events(run.run_id))

    return compute_flakiness_from_events(
        chronological_events,
        runs_analyzed=len(runs),
        engine=engine,
    )


def _priority_for_score(score: float) -> RiskPriority:
    if score >= 70.0:
        return "critical"
    if score >= 45.0:
        return "high"
    if score >= 20.0:
        return "medium"
    return "low"


def _changed_tokens(paths: Sequence[str]) -> list[tuple[str, set[str]]]:
    extracted: list[tuple[str, set[str]]] = []
    for raw in paths:
        norm = raw.replace("\\", "/").lower()
        tokens = set(_WORD_RE.findall(norm))
        stem = Path(norm).stem.lower()
        if stem and len(stem) >= 3:
            tokens.add(stem)
        extracted.append((norm, tokens))
    return extracted


def select_risk_based_tests(
    *,
    config: QAMeshConfig,
    registry: PluginRegistry,
    store: RunStore,
    root_dir: Path | None = None,
    changed_files: Sequence[str] = (),
    history_limit: int = 30,
    max_tests: int | None = None,
    min_risk_score: float = 0.0,
) -> RiskSelectionPlan:
    """Rank test candidates deterministically by change proximity, failures, and flakiness."""
    resolved_root = (root_dir or Path.cwd()).resolve()
    flake_report = analyze_flakiness(store, limit=history_limit)
    insights_by_case: dict[tuple[str, str], FlakyTestInsight] = {
        (ins.engine_name, ins.test_case): ins for ins in flake_report.insights
    }

    plan = create_test_plan(config=config, registry=registry, root_dir=resolved_root)
    routes = discover_routes(config=config, root_dir=resolved_root)

    # Collect unique (engine, layer, test_case, hints) candidates from history + discovery
    candidates: dict[tuple[str, str], tuple[LayerType, set[str]]] = {}
    for ins in flake_report.insights:
        hints = set(_WORD_RE.findall(f"{ins.engine_name} {ins.suite_name} {ins.test_case}".lower()))
        candidates[(ins.engine_name, ins.test_case)] = (ins.layer, hints)

    engine_for_layer: dict[LayerType, str] = {}
    for step in plan.steps:
        engine_for_layer.setdefault(step.layer, step.engine)
    for meta in registry.list_engines():
        engine_for_layer.setdefault(meta.layer, meta.name)

    for rt in routes.routes:
        eng = engine_for_layer.get(rt.layer)
        if not eng:
            continue
        case_label = rt.test_case or rt.route
        hints = set(_WORD_RE.findall(f"{rt.route} {case_label} {rt.source}".lower()))
        key = (eng, case_label)
        if key in candidates:
            candidates[key][1].update(hints)
        else:
            candidates[key] = (rt.layer, hints)

    parsed_changes = _changed_tokens(changed_files)
    scored: list[RiskScoredCandidate] = []

    for (eng_name, test_name), (layer, hints) in candidates.items():
        score = 0.0
        reasons: list[str] = []
        matched_files: list[str] = []

        # 1. Change impact proximity (0..45)
        if parsed_changes:
            layer_words = set(_LAYER_HINTS.get(layer, ()))
            best_change_pts = 0.0
            for norm_path, path_tokens in parsed_changes:
                direct_overlap = hints & path_tokens
                layer_overlap = layer_words & path_tokens
                if direct_overlap:
                    matched_files.append(norm_path)
                    best_change_pts = max(
                        best_change_pts, 35.0 + min(10.0, 5.0 * len(direct_overlap))
                    )
                    reasons.append(
                        f"direct token match with changed file '{norm_path}' "
                        f"({', '.join(sorted(direct_overlap)[:3])})"
                    )
                elif layer_overlap:
                    matched_files.append(norm_path)
                    best_change_pts = max(best_change_pts, 20.0)
                    reasons.append(f"layer '{layer.value}' impacted by changed path '{norm_path}'")
            score += min(45.0, best_change_pts)

        # 2. Recent failure & flakiness history (0..40)
        insight = insights_by_case.get((eng_name, test_name))
        fail_rate = 0.0
        flake_rate = 0.0
        if insight is not None:
            fail_total = insight.failed_count + insight.error_count
            fail_rate = round(fail_total / insight.total_executions, 4)
            flake_rate = insight.flake_rate
            if insight.last_status in {EventStatus.FAILED, EventStatus.ERROR}:
                score += 25.0
                reasons.append(f"last run status was '{insight.last_status.value}'")
            if fail_rate > 0:
                pts = round(15.0 * fail_rate, 2)
                score += pts
                reasons.append(f"historical failure rate {fail_rate:.0%}")
            if flake_rate > 0:
                pts = round(15.0 * flake_rate, 2)
                score += pts
                reasons.append(
                    f"flaky history (rate={flake_rate:.2f}, flips={insight.transitions})"
                )
        else:
            score += 12.0
            reasons.append("previously untested route/candidate")

        # 3. Critical layer baseline weight (0..10)
        if layer in {LayerType.API, LayerType.WEB, LayerType.ACCESSIBILITY}:
            score += 5.0

        clamped = round(min(100.0, max(0.0, score)), 2)
        if clamped < min_risk_score:
            continue

        scored.append(
            RiskScoredCandidate(
                test_key=f"{eng_name}::{test_name}",
                engine_name=eng_name,
                layer=layer,
                test_filter=test_name,
                risk_score=clamped,
                priority=_priority_for_score(clamped),
                reasons=reasons,
                changed_file_matches=sorted(set(matched_files)),
                historical_failure_rate=fail_rate,
                flake_rate=flake_rate,
            )
        )

    scored.sort(key=lambda item: (-item.risk_score, item.test_key))
    selected = scored[:max_tests] if max_tests is not None else scored

    filters_by_engine: dict[tuple[str, LayerType], list[str]] = defaultdict(list)
    for item in selected:
        filters_by_engine[(item.engine_name, item.layer)].append(item.test_filter)

    recommended_steps: list[PlannedStep] = []
    for (eng_name, layer), filters in sorted(
        filters_by_engine.items(),
        key=lambda kv: (
            -max(
                (c.risk_score for c in selected if c.engine_name == kv[0][0]),
                default=0.0,
            )
        ),
    ):
        unique_filters = sorted(set(filters))
        cli_flags = " ".join(f"--filter {flt}" for flt in unique_filters[:10])
        cli_cmd = f"qamesh run --engine {eng_name} --suite risk-selected {cli_flags}".strip()
        recommended_steps.append(
            PlannedStep(
                engine=eng_name,
                layer=layer,
                suite_name="risk-selected",
                test_filters=unique_filters,
                cli_command=cli_cmd,
                rationale=f"Selected {len(unique_filters)} prioritized target(s) by risk score",
            )
        )

    return RiskSelectionPlan(
        project_name=config.project_name,
        changed_files=list(changed_files),
        total_candidates=len(candidates),
        selected_count=len(selected),
        selected=selected,
        recommended_steps=recommended_steps,
    )
