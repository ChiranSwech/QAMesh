"""Flakiness intelligence and deterministic risk-based test selection analytics."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Literal, cast

from pydantic import Field

from qamesh.core.config.models import QAMeshConfig
from qamesh.core.discovery.project import PlannedStep, create_test_plan, discover_routes
from qamesh.core.events.schema_v1 import (
    EventSchemaV1,
    EventStatus,
    LayerType,
    RunProvenance,
    StrictSchemaModel,
)
from qamesh.core.plugins.registry import PluginRegistry
from qamesh.core.reporting.impact_map import TestImpactMap
from qamesh.core.storage.base import RunStore

FlakeClassification = Literal[
    "stable",
    "flaky",
    "consistently_failing",
    "fixed",
    "regressed",
    "inconsistent_same_revision",
    "mixed_revision_history",
    "insufficient_history",
]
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
    revisions: list[str] = Field(default_factory=list[str])
    retry_attempts: list[int] = Field(default_factory=list[int])
    provenance_available: bool = False
    fingerprints: list[str] = Field(default_factory=list[str])
    history: list[str] = Field(default_factory=list[str])


class FlakinessReport(StrictSchemaModel):
    """Aggregated flakiness summary across recent persisted runs."""

    runs_analyzed: int = Field(ge=0)
    total_unique_tests: int = Field(ge=0)
    flaky_tests: int = Field(ge=0)
    consistently_failing_tests: int = Field(ge=0)
    stable_tests: int = Field(ge=0)
    fixed_tests: int = Field(default=0, ge=0)
    regressed_tests: int = Field(default=0, ge=0)
    inconsistent_same_revision_tests: int = Field(default=0, ge=0)
    insufficient_history_tests: int = Field(default=0, ge=0)
    insights_limit: int | None = Field(default=None, ge=1)
    insights_truncated: bool = False
    insights: list[FlakyTestInsight] = Field(default_factory=list[FlakyTestInsight])


class RiskScoredCandidate(StrictSchemaModel):
    """Ranked candidate with transparent, explicitly uncalibrated score evidence."""

    test_key: str
    engine_name: str
    layer: LayerType
    test_filter: str
    risk_score: float = Field(ge=0.0, le=100.0)
    score_basis: Literal["heuristic_rank_not_probability"] = "heuristic_rank_not_probability"
    priority: RiskPriority
    selection_sources: list[
        Literal["explicit_mapping", "coverage", "name_based_hint", "history"]
    ] = Field(
        default_factory=lambda: cast(
            list[Literal["explicit_mapping", "coverage", "name_based_hint", "history"]], []
        )
    )
    reasons: list[str] = Field(default_factory=list[str])
    changed_file_matches: list[str] = Field(default_factory=list[str])
    matched_impact_rules: list[str] = Field(default_factory=list[str])
    historical_failure_rate: float = Field(ge=0.0, le=1.0)
    flake_rate: float = Field(ge=0.0, le=1.0)


class RiskSelectionPlan(StrictSchemaModel):
    """Prioritized execution selection output from deterministic risk-based scoring."""

    project_name: str
    changed_files: list[str] = Field(default_factory=list[str])
    selection_mode: Literal["impact_mapped", "name_based_hint", "history_only"]
    total_candidates: int = Field(ge=0)
    selected_count: int = Field(ge=0)
    selected: list[RiskScoredCandidate] = Field(default_factory=list[RiskScoredCandidate])
    recommended_steps: list[PlannedStep] = Field(default_factory=list[PlannedStep])


def event_attempt_number(event: EventSchemaV1) -> int:
    value = event.retry_attempt
    if value is None:
        value = event.metadata.get("retry_attempt", event.metadata.get("attempt"))
    try:
        parsed = int(value) if value is not None else 0
    except (TypeError, ValueError):
        return 0
    return parsed if parsed >= 1 else 0


_FLAKINESS_RANK_ORDER = {
    "flaky": 0,
    "regressed": 1,
    "inconsistent_same_revision": 2,
    "mixed_revision_history": 3,
    "consistently_failing": 4,
    "fixed": 5,
    "insufficient_history": 6,
    "stable": 7,
}


class _FlakinessState:
    """Compact per-test accumulator used while reading event pages."""

    def __init__(self, key: str, event: EventSchemaV1) -> None:
        self.key = key
        self.engine_name = event.engine_name
        self.layer = event.layer
        self.suite_name = event.suite_name
        self.test_case = event.test_case
        self.total_executions = 0
        self.passed_count = 0
        self.failed_count = 0
        self.error_count = 0
        self.transitions = 0
        self.previous_outcome: bool | None = None
        self.last_status = event.status
        self.last_run_id = event.run_id
        self.history: list[str] = []
        self.fingerprints: set[str] = set()
        self.revision_order: list[str] = []
        self.revision_outcomes: dict[str, set[bool]] = {}
        self.revision_counts: dict[str, int] = {}
        self.missing_revision = False
        self.retry_statuses: dict[tuple[str, str | None], set[bool]] = defaultdict(set)
        self.retry_numbers: dict[tuple[str, str | None], set[int]] = defaultdict(set)
        self.retry_attempts: list[int] = []

    def add(self, event: EventSchemaV1, revision: str | None) -> None:
        self.total_executions += 1
        self.passed_count += event.status == EventStatus.PASSED
        self.failed_count += event.status == EventStatus.FAILED
        self.error_count += event.status == EventStatus.ERROR
        self.last_status = event.status
        self.last_run_id = event.run_id
        self.history.append(event.status.value)
        if len(self.history) > 20:
            del self.history[0]
        if event.error_fingerprint:
            self.fingerprints.add(event.error_fingerprint)

        if event.status not in {EventStatus.PASSED, EventStatus.FAILED, EventStatus.ERROR}:
            return

        outcome = event.status == EventStatus.PASSED
        if self.previous_outcome is not None and self.previous_outcome != outcome:
            self.transitions += 1
        self.previous_outcome = outcome
        if revision is None:
            self.missing_revision = True
        else:
            if revision not in self.revision_outcomes:
                self.revision_order.append(revision)
                self.revision_outcomes[revision] = set()
                self.revision_counts[revision] = 0
            self.revision_outcomes[revision].add(outcome)
            self.revision_counts[revision] += 1

        attempt_number = event_attempt_number(event)
        if attempt_number >= 1:
            retry_key = (event.run_id, revision)
            self.retry_statuses[retry_key].add(outcome)
            self.retry_numbers[retry_key].add(attempt_number)
            self.retry_attempts.append(attempt_number)

    def classify(self) -> tuple[FlakeClassification, float]:
        retry_flake = any(
            len(statuses) > 1 and len(self.retry_numbers[key]) > 1
            for key, statuses in self.retry_statuses.items()
        )
        if retry_flake:
            return "flaky", 1.0
        if self.missing_revision or self.previous_outcome is None:
            return "insufficient_history", 0.0
        outcomes = [self.revision_outcomes[revision] for revision in self.revision_order]
        if any(len(revision_outcomes) > 1 for revision_outcomes in outcomes):
            return "inconsistent_same_revision", 0.0
        if len(self.revision_order) >= 2:
            flattened = [next(iter(revision_outcomes)) for revision_outcomes in outcomes]
            if all(flattened):
                return "stable", 0.0
            if not any(flattened):
                return "consistently_failing", 0.0
            if all(flattened[:1]) and not any(flattened[1:]):
                return "regressed", 0.0
            if not any(flattened[:1]) and all(flattened[1:]):
                return "fixed", 0.0
            return "mixed_revision_history", 0.0
        if len(self.revision_order) == 1:
            outcomes_for_revision = outcomes[0]
            if (
                outcomes_for_revision == {True}
                and self.revision_counts[self.revision_order[0]] >= 2
            ):
                return "stable", 0.0
            if (
                outcomes_for_revision == {False}
                and self.revision_counts[self.revision_order[0]] >= 2
            ):
                return "consistently_failing", 0.0
        return "insufficient_history", 0.0

    def sort_key(self) -> tuple[int, float, int, int, str]:
        classification, flake_rate = self.classify()
        return (
            _FLAKINESS_RANK_ORDER[classification],
            -flake_rate,
            -self.transitions,
            -(self.failed_count + self.error_count),
            self.key,
        )

    def to_insight(self) -> FlakyTestInsight:
        classification, flake_rate = self.classify()
        return FlakyTestInsight(
            test_key=self.key,
            engine_name=self.engine_name,
            layer=self.layer,
            suite_name=self.suite_name,
            test_case=self.test_case,
            total_executions=self.total_executions,
            passed_count=self.passed_count,
            failed_count=self.failed_count,
            error_count=self.error_count,
            transitions=self.transitions,
            flake_rate=flake_rate,
            classification=classification,
            last_status=self.last_status,
            last_run_id=self.last_run_id,
            fingerprints=sorted(self.fingerprints),
            history=self.history.copy(),
            revisions=self.revision_order.copy(),
            retry_attempts=sorted(self.retry_attempts),
            provenance_available=not self.missing_revision and bool(self.revision_order),
        )


def _revision_for_event(
    event: EventSchemaV1,
    run_provenance: Mapping[str, RunProvenance | None] | None,
) -> str | None:
    provenance = run_provenance.get(event.run_id) if run_provenance is not None else None
    if provenance is not None and provenance.commit_sha:
        return provenance.commit_sha
    for name in ("commit_sha", "head_sha", "revision"):
        value = event.metadata.get(name)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _finalize_flakiness(
    states: Mapping[str, _FlakinessState],
    *,
    runs_analyzed: int,
    insights_limit: int | None,
) -> FlakinessReport:
    counts = {name: 0 for name in _FLAKINESS_RANK_ORDER}
    for state in states.values():
        counts[state.classify()[0]] += 1
    ordered = sorted(states.values(), key=_FlakinessState.sort_key)
    visible = ordered if insights_limit is None else ordered[:insights_limit]
    return FlakinessReport(
        runs_analyzed=runs_analyzed,
        total_unique_tests=len(states),
        flaky_tests=counts["flaky"],
        consistently_failing_tests=counts["consistently_failing"],
        stable_tests=counts["stable"],
        fixed_tests=counts["fixed"],
        regressed_tests=counts["regressed"],
        inconsistent_same_revision_tests=counts["inconsistent_same_revision"],
        insufficient_history_tests=counts["insufficient_history"],
        insights_limit=insights_limit,
        insights_truncated=insights_limit is not None and len(states) > insights_limit,
        insights=[state.to_insight() for state in visible],
    )


def compute_flakiness_from_events(
    events: Sequence[EventSchemaV1],
    *,
    runs_analyzed: int = 1,
    engine: str | None = None,
    run_provenance: Mapping[str, RunProvenance | None] | None = None,
    run_order: Mapping[str, int] | None = None,
    insights_limit: int | None = None,
) -> FlakinessReport:
    """Separate explicit retry instability from revision-to-revision regressions and fixes."""
    ordered_events = sorted(
        (event for event in events if engine is None or event.engine_name == engine),
        key=lambda event: (
            run_order.get(event.run_id, 0) if run_order is not None else 0,
            event.started_at,
            event_attempt_number(event),
            event.event_id,
        ),
    )
    states: dict[str, _FlakinessState] = {}
    for event in ordered_events:
        key = event.test_id or (
            f"{event.engine_name}::{event.layer.value}::{event.suite_name}::{event.test_case}"
        )
        state = states.get(key)
        if state is None:
            state = states[key] = _FlakinessState(key, event)
        state.add(event, _revision_for_event(event, run_provenance))
    return _finalize_flakiness(
        states,
        runs_analyzed=runs_analyzed,
        insights_limit=insights_limit,
    )


def analyze_flakiness(
    store: RunStore,
    *,
    limit: int = 30,
    engine: str | None = None,
    insights_limit: int = 200,
) -> FlakinessReport:
    """Stream recent run pages and retain a bounded ranked insight list."""
    if isinstance(insights_limit, bool) or not 1 <= insights_limit <= 5000:
        raise ValueError("Flakiness insights limit must be between 1 and 5000")
    store.initialize()
    runs = list(reversed(store.list_runs(limit=limit)))
    run_provenance = {run.run_id: run.provenance for run in runs}
    states: dict[str, _FlakinessState] = {}
    for run in runs:
        cursor: str | None = None
        while True:
            page = store.list_events_page(
                run.run_id,
                limit=1000,
                cursor=cursor,
                include_total=False,
                include_evidence=False,
                order_retries=True,
            )
            for event in page.items:
                if engine is not None and event.engine_name != engine:
                    continue
                key = event.test_id or (
                    f"{event.engine_name}::{event.layer.value}::"
                    f"{event.suite_name}::{event.test_case}"
                )
                state = states.get(key)
                if state is None:
                    state = states[key] = _FlakinessState(key, event)
                state.add(event, _revision_for_event(event, run_provenance))
            if page.next_cursor is None:
                break
            cursor = page.next_cursor

    return _finalize_flakiness(
        states,
        runs_analyzed=len(runs),
        insights_limit=insights_limit,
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
    impact_map: TestImpactMap | None = None,
) -> RiskSelectionPlan:
    """Rank candidates using explicit mappings, history, and visibly weak name hints."""
    resolved_root = (root_dir or Path.cwd()).resolve()
    flake_report = analyze_flakiness(store, limit=history_limit)
    insights_by_key = {ins.test_key: ins for ins in flake_report.insights}

    plan = create_test_plan(config=config, registry=registry, root_dir=resolved_root)
    routes = discover_routes(config=config, root_dir=resolved_root)

    # Collect unique (engine, layer, test_case, hints) candidates from history + discovery
    candidates: dict[tuple[str, str], tuple[LayerType, set[str], str, set[str], str]] = {}
    for ins in flake_report.insights:
        hints = set(_WORD_RE.findall(f"{ins.engine_name} {ins.suite_name} {ins.test_case}".lower()))
        identifiers = {ins.test_key, f"{ins.engine_name}::{ins.test_case}", ins.test_case}
        candidates[(ins.engine_name, ins.test_key)] = (
            ins.layer,
            hints,
            ins.test_key,
            identifiers,
            ins.test_case,
        )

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
        route_test_key = f"{eng}::{rt.layer.value}::{case_label}"
        candidates.setdefault(
            (eng, route_test_key),
            (
                rt.layer,
                hints,
                route_test_key,
                {route_test_key, f"{eng}::{case_label}", case_label},
                case_label,
            ),
        )

    parsed_changes = _changed_tokens(changed_files)
    scored: list[RiskScoredCandidate] = []

    for (candidate_engine, _), (
        layer,
        hints,
        test_key,
        identifiers,
        test_name,
    ) in candidates.items():
        score = 0.0
        reasons: list[str] = []
        matched_files: list[str] = []
        matched_rules: list[str] = []
        sources: set[Literal["explicit_mapping", "coverage", "name_based_hint", "history"]] = set()

        # Exact, user-owned impact mappings are the strongest selection evidence.
        if parsed_changes:
            layer_words = set(_LAYER_HINTS.get(layer, ()))
            for norm_path, path_tokens in parsed_changes:
                rules = impact_map.matching_rules(norm_path) if impact_map is not None else ()
                matching_rules = [rule for rule in rules if identifiers.intersection(rule.test_ids)]
                for rule in matching_rules:
                    source = rule.source
                    sources.add(source)
                    matched_files.append(norm_path)
                    matched_rules.append(rule.path_glob)
                    score += 100.0 if source == "explicit_mapping" else 80.0
                    rule_detail = f"{source} rule '{rule.path_glob}' maps to this test"
                    if rule.rationale:
                        rule_detail += f": {rule.rationale}"
                    reasons.append(rule_detail)

                direct_overlap = hints & path_tokens
                layer_overlap = layer_words & path_tokens
                if direct_overlap:
                    matched_files.append(norm_path)
                    score += 10.0
                    sources.add("name_based_hint")
                    reasons.append(
                        f"name-based hint only: changed path '{norm_path}' shares token(s) "
                        f"{', '.join(sorted(direct_overlap)[:3])}"
                    )
                elif layer_overlap and not matching_rules:
                    matched_files.append(norm_path)
                    score += 5.0
                    sources.add("name_based_hint")
                    reasons.append(
                        f"name-based layer hint only: changed path '{norm_path}' may affect "
                        f"the {layer.value} layer"
                    )

        # Historical outcomes are supporting rank evidence, not change-impact proof.
        insight = insights_by_key.get(test_key)
        eng_name = insight.engine_name if insight is not None else candidate_engine
        fail_rate = 0.0
        flake_rate = 0.0
        if insight is not None:
            fail_total = insight.failed_count + insight.error_count
            fail_rate = round(fail_total / insight.total_executions, 4)
            flake_rate = insight.flake_rate
            if insight.last_status in {EventStatus.FAILED, EventStatus.ERROR}:
                score += 25.0
                sources.add("history")
                reasons.append(f"last run status was '{insight.last_status.value}'")
            if fail_rate > 0:
                pts = round(15.0 * fail_rate, 2)
                score += pts
                sources.add("history")
                reasons.append(f"historical failure rate {fail_rate:.0%}")
            if flake_rate > 0:
                pts = round(15.0 * flake_rate, 2)
                score += pts
                sources.add("history")
                reasons.append(f"confirmed same-run retry instability (rate={flake_rate:.2f})")

        clamped = round(min(100.0, max(0.0, score)), 2)
        if clamped < min_risk_score:
            continue

        scored.append(
            RiskScoredCandidate(
                test_key=test_key,
                engine_name=eng_name,
                layer=layer,
                test_filter=test_name,
                risk_score=clamped,
                score_basis="heuristic_rank_not_probability",
                priority=_priority_for_score(clamped),
                selection_sources=sorted(sources),
                reasons=reasons,
                changed_file_matches=sorted(set(matched_files)),
                matched_impact_rules=sorted(set(matched_rules)),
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
        selection_mode=(
            "impact_mapped"
            if changed_files and impact_map is not None and impact_map.rules
            else ("name_based_hint" if changed_files else "history_only")
        ),
        total_candidates=len(candidates),
        selected_count=len(selected),
        selected=selected,
        recommended_steps=recommended_steps,
    )
