"""Phase 2 Quality Intelligence: root-cause correlation, reliability, retries, and actions."""

from __future__ import annotations

import heapq
import re
from collections import defaultdict
from collections.abc import Sequence
from typing import Literal

from pydantic import Field

from qamesh.core.events.schema_v1 import (
    EventSchemaV1,
    EventStatus,
    LayerType,
    StrictSchemaModel,
)
from qamesh.core.reporting.analytics import (
    FlakyTestInsight,
    compute_flakiness_from_events,
    event_attempt_number,
)

ConfidenceLevel = Literal["high", "medium", "low"]
ReliabilityTier = Literal["rock_solid", "reliable", "fragile", "unreliable"]
RecommendationPriority = Literal["critical", "high", "medium", "low"]

_UPSTREAM_ORDER: dict[LayerType, int] = {
    LayerType.CORE: 0,
    LayerType.API: 1,
    LayerType.PERFORMANCE: 2,
    LayerType.AI_EVAL: 3,
    LayerType.WEB: 4,
    LayerType.MOBILE: 5,
    LayerType.ACCESSIBILITY: 6,
    LayerType.EXPLORATORY: 7,
}

_WORD_RE = re.compile(r"[a-z0-9]{3,}")
_CHANGE_LAYER_HINTS: dict[LayerType, tuple[str, ...]] = {
    LayerType.API: ("api", "endpoint", "route", "schema", "server", "controller", "http"),
    LayerType.WEB: ("web", "ui", "frontend", "page", "component", "browser", "playwright", "css"),
    LayerType.MOBILE: ("mobile", "android", "ios", "native", "app", "screen"),
    LayerType.ACCESSIBILITY: ("a11y", "accessibility", "wcag", "aria", "rtl"),
    LayerType.PERFORMANCE: ("perf", "k6", "load", "benchmark", "latency"),
    LayerType.AI_EVAL: ("eval", "prompt", "llm", "rag", "agent", "model"),
    LayerType.CORE: ("core", "config", "storage", "runner", "plugin", "reporting"),
}


class RootCauseCorrelation(StrictSchemaModel):
    """Cross-layer failure correlation identifying probable origin and cascade."""

    root_cause_key: str
    correlation_basis: Literal["trace_id", "error_fingerprint"]
    probable_origin_layer: LayerType
    affected_layers: list[LayerType] = Field(default_factory=list[LayerType])
    affected_engines: list[str] = Field(default_factory=list[str])
    affected_tests: list[str] = Field(default_factory=list[str])
    error_summary: str
    confidence: ConfidenceLevel
    explanation: str


class TestReliabilityScore(StrictSchemaModel):
    """Deterministic 0-100 reliability index for a single test case."""

    test_key: str
    engine_name: str
    layer: LayerType
    score: float = Field(ge=0.0, le=100.0)
    tier: ReliabilityTier
    total_executions: int = Field(ge=1)
    pass_rate: float = Field(ge=0.0, le=1.0)
    flake_transitions: int = Field(ge=0)
    retry_passes: int = Field(ge=0)
    reason: str


class RetryAnalytics(StrictSchemaModel):
    """First-attempt pass yield vs eventual pass rate grouped by logical test execution."""

    total_executed: int = Field(ge=0)
    total_attempts: int = Field(default=0, ge=0)
    first_attempt_passed: int = Field(ge=0)
    first_attempt_failed: int = Field(default=0, ge=0)
    passed_on_retry: int = Field(ge=0)
    warn_count: int = Field(default=0, ge=0)
    failed_all_attempts: int = Field(ge=0)
    interrupted_retry_count: int = Field(default=0, ge=0)
    first_pass_yield_pct: float = Field(ge=0.0, le=100.0)
    eventual_pass_rate_pct: float = Field(ge=0.0, le=100.0)
    first_attempt_failure_rate_pct: float = Field(default=0.0, ge=0.0, le=100.0)
    eventual_failure_rate_pct: float = Field(default=0.0, ge=0.0, le=100.0)
    retry_recovery_rate_pct: float = Field(default=0.0, ge=0.0, le=100.0)
    retried_tests: list[str] = Field(default_factory=list[str])


class ChangeImpactItem(StrictSchemaModel):
    """Impact assessment for a single changed file path."""

    changed_file: str
    impacted_layers: list[LayerType] = Field(default_factory=list[LayerType])
    matched_tests: list[str] = Field(default_factory=list[str])
    covered: bool
    note: str


class QualityRecommendation(StrictSchemaModel):
    """Actionable risk-ranked engineering recommendation grounded in run data."""

    priority: RecommendationPriority
    category: str
    title: str
    action: str
    related_items: list[str] = Field(default_factory=list[str])


class QualityIntelligenceReport(StrictSchemaModel):
    """Aggregated Phase 2 Quality Intelligence bundle."""

    overall_reliability_index: float = Field(ge=0.0, le=100.0)
    reliability_tier: ReliabilityTier
    root_causes: list[RootCauseCorrelation] = Field(default_factory=list[RootCauseCorrelation])
    test_reliability: list[TestReliabilityScore] = Field(default_factory=list[TestReliabilityScore])
    test_reliability_limit: int | None = Field(default=None, ge=1)
    test_reliability_truncated: bool = False
    retry_analytics: RetryAnalytics
    change_impact: list[ChangeImpactItem] = Field(default_factory=list[ChangeImpactItem])
    recommendations: list[QualityRecommendation] = Field(
        default_factory=list[QualityRecommendation]
    )


def _tier_for_score(score: float) -> ReliabilityTier:
    if score >= 90.0:
        return "rock_solid"
    if score >= 75.0:
        return "reliable"
    if score >= 50.0:
        return "fragile"
    return "unreliable"


def _event_retry_count(ev: EventSchemaV1) -> int:
    for key in ("retry", "retries", "retry_count"):
        raw = ev.metadata.get(key)
        if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0:
            return raw
    attempt = ev.metadata.get("attempt")
    if isinstance(attempt, int) and not isinstance(attempt, bool) and attempt > 1:
        return attempt - 1
    if ev.metadata.get("is_retry") is True:
        return 1
    return 0


def correlate_root_causes(events: Sequence[EventSchemaV1]) -> list[RootCauseCorrelation]:
    """Correlate failures across layers by W3C trace_id and error_fingerprint."""
    bad = [ev for ev in events if ev.status in (EventStatus.FAILED, EventStatus.ERROR)]
    if not bad:
        return []

    by_trace: dict[str, list[EventSchemaV1]] = defaultdict(list)
    for ev in bad:
        if ev.trace_id:
            by_trace[ev.trace_id].append(ev)

    results: list[RootCauseCorrelation] = []
    consumed_ids: set[str] = set()

    for trace_id, group in by_trace.items():
        distinct_layers = sorted(
            {ev.layer for ev in group},
            key=lambda layer: _UPSTREAM_ORDER.get(layer, 99),
        )
        if len(distinct_layers) >= 2:
            origin = distinct_layers[0]
            origin_ev = next(ev for ev in group if ev.layer == origin)
            span_ids = {ev.span_id for ev in group}
            has_parent_link = any(
                ev.parent_span_id is not None and ev.parent_span_id in span_ids for ev in group
            )
            has_echoed_tp = any(bool(ev.metadata.get("correlated_traceparents")) for ev in group)
            confirmed = has_parent_link or has_echoed_tp
            conf_level: ConfidenceLevel = "high" if confirmed else "medium"
            basis_note = (
                "Confirmed via traceparent echo or parent_span link."
                if confirmed
                else (
                    "Probable correlation (shared trace_id only; no echoed traceparent "
                    "or parent_span link)."
                )
            )
            err_msg = (
                f"{origin_ev.error.error_type}: {origin_ev.error.message}"
                if origin_ev.error
                else f"Failure in {origin.value}/{origin_ev.engine_name}"
            )
            results.append(
                RootCauseCorrelation(
                    root_cause_key=f"trace:{trace_id}",
                    correlation_basis="trace_id",
                    probable_origin_layer=origin,
                    affected_layers=distinct_layers,
                    affected_engines=sorted({ev.engine_name for ev in group}),
                    affected_tests=sorted({f"{ev.suite_name}::{ev.test_case}" for ev in group}),
                    error_summary=err_msg,
                    confidence=conf_level,
                    explanation=(
                        f"{len(group)} failures across "
                        f"{', '.join(layer.value for layer in distinct_layers)} share W3C trace "
                        f"{trace_id[:12]}... Probable origin: {origin.value}. {basis_note}"
                    ),
                )
            )
            consumed_ids.update(ev.event_id for ev in group)

    by_fp: dict[str, list[EventSchemaV1]] = defaultdict(list)
    for ev in bad:
        if ev.event_id in consumed_ids:
            continue
        fp = ev.error_fingerprint or f"unclassified:{ev.engine_name}:{ev.test_case}"
        by_fp[fp].append(ev)

    for fp, group in sorted(by_fp.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        distinct_layers = sorted(
            {ev.layer for ev in group},
            key=lambda layer: _UPSTREAM_ORDER.get(layer, 99),
        )
        origin = distinct_layers[0]
        origin_ev = next((ev for ev in group if ev.error is not None), group[0])
        err_msg = (
            f"{origin_ev.error.error_type}: {origin_ev.error.message}"
            if origin_ev.error
            else f"Failure in {origin.value}/{origin_ev.engine_name}"
        )
        conf: ConfidenceLevel = "medium" if len(group) >= 2 else "low"
        results.append(
            RootCauseCorrelation(
                root_cause_key=f"fp:{fp}",
                correlation_basis="error_fingerprint",
                probable_origin_layer=origin,
                affected_layers=distinct_layers,
                affected_engines=sorted({ev.engine_name for ev in group}),
                affected_tests=sorted({f"{ev.suite_name}::{ev.test_case}" for ev in group}),
                error_summary=err_msg,
                confidence=conf,
                explanation=(
                    f"{len(group)} failure(s) matched error fingerprint {fp} "
                    f"in {', '.join(layer.value for layer in distinct_layers)}."
                ),
            )
        )

    return results


def _logical_execution_key(ev: EventSchemaV1) -> tuple[str, str, str, str, str, str, str]:
    """Derive a backward-compatible logical execution identity for retry grouping.

    Prefers explicit stable identifiers emitted by adapters (``execution_id``,
    ``invocation_id``, ``test_id``, ``nodeid``) before falling back to ``test_case``,
    and includes shard and device profile metadata when present.
    """
    stable_id = ""
    for meta_key in ("execution_id", "invocation_id", "test_id", "nodeid"):
        raw = ev.metadata.get(meta_key)
        if isinstance(raw, str) and raw.strip():
            stable_id = raw.strip()
            break
    if not stable_id:
        stable_id = ev.test_case

    shard_id = ""
    for shard_key in ("shard_id", "shard"):
        raw_shard = ev.metadata.get(shard_key)
        if raw_shard is not None and str(raw_shard).strip():
            shard_id = str(raw_shard).strip()
            break

    device_profile = str(ev.device_info.get("profile_name") or "")
    return (
        ev.run_id,
        ev.engine_name,
        ev.layer.value,
        ev.suite_name,
        stable_id,
        shard_id,
        device_profile,
    )


def compute_retry_analytics(events: Sequence[EventSchemaV1]) -> RetryAnalytics:
    """Group retry attempts into logical test executions within each run.

    Two attempts of the same logical test inside the same ``run_id`` count as ONE
    logical execution with retries. Distinct invocations, shards, devices, or separate
    ``run_id``s count as independent logical executions.
    """
    seen_ids: set[str] = set()
    grouped: dict[tuple[str, str, str, str, str, str, str], list[EventSchemaV1]] = defaultdict(list)

    for ev in events:
        if ev.event_id in seen_ids:
            continue
        seen_ids.add(ev.event_id)
        if ev.status == EventStatus.SKIPPED:
            continue
        grouped[_logical_execution_key(ev)].append(ev)

    total_logical = len(grouped)
    total_attempts = 0
    first_pass = 0
    first_fail = 0
    retry_pass = 0
    warn_count = 0
    failed_all = 0
    interrupted_retries = 0
    retried_tests: list[str] = []

    for attempts in grouped.values():
        ordered = sorted(
            attempts,
            key=lambda e: (_event_retry_count(e), e.started_at, e.event_id),
        )
        total_attempts += len(ordered)
        first = ordered[0]
        last = ordered[-1]
        has_retry = len(ordered) > 1 or any(_event_retry_count(e) > 0 for e in ordered)
        bad_statuses = {EventStatus.FAILED, EventStatus.ERROR}

        if has_retry:
            retried_tests.append(f"{last.suite_name}::{last.test_case}")

        if len(ordered) > 1:
            if first.status in bad_statuses:
                first_fail += 1
                if last.status == EventStatus.PASSED:
                    retry_pass += 1
                elif last.status == EventStatus.WARN:
                    warn_count += 1
                else:
                    failed_all += 1
                    if last.metadata.get("interrupted") is True:
                        interrupted_retries += 1
            elif first.status == EventStatus.PASSED:
                first_pass += 1
            elif first.status == EventStatus.WARN:
                warn_count += 1
            else:
                first_fail += 1
                failed_all += 1
        else:
            ev = ordered[0]
            retries = _event_retry_count(ev)
            if ev.status == EventStatus.PASSED:
                if retries > 0:
                    first_fail += 1
                    retry_pass += 1
                else:
                    first_pass += 1
            elif ev.status == EventStatus.WARN:
                warn_count += 1
            else:
                first_fail += 1
                failed_all += 1

    fpy = round((first_pass / total_logical) * 100.0, 1) if total_logical > 0 else 0.0
    eventual = (
        round(((first_pass + retry_pass) / total_logical) * 100.0, 1) if total_logical > 0 else 0.0
    )
    first_fail_rate = round((first_fail / total_logical) * 100.0, 1) if total_logical > 0 else 0.0
    eventual_fail_rate = (
        round((failed_all / total_logical) * 100.0, 1) if total_logical > 0 else 0.0
    )
    recovery_rate = round((retry_pass / first_fail) * 100.0, 1) if first_fail > 0 else 0.0

    return RetryAnalytics(
        total_executed=total_logical,
        total_attempts=total_attempts,
        first_attempt_passed=first_pass,
        first_attempt_failed=first_fail,
        passed_on_retry=retry_pass,
        warn_count=warn_count,
        failed_all_attempts=failed_all,
        interrupted_retry_count=interrupted_retries,
        first_pass_yield_pct=fpy,
        eventual_pass_rate_pct=eventual,
        first_attempt_failure_rate_pct=first_fail_rate,
        eventual_failure_rate_pct=eventual_fail_rate,
        retry_recovery_rate_pct=recovery_rate,
        retried_tests=sorted(set(retried_tests)),
    )


def compute_reliability_scores(
    events: Sequence[EventSchemaV1],
    flaky_insights: Sequence[FlakyTestInsight] | None = None,
) -> tuple[float, ReliabilityTier, list[TestReliabilityScore]]:
    """Compute a deterministic 0-100 reliability index per test and overall."""
    overall, tier, scores, _, _ = _compute_reliability_scores(events, flaky_insights)
    return overall, tier, scores


def _compute_reliability_scores(
    events: Sequence[EventSchemaV1],
    flaky_insights: Sequence[FlakyTestInsight] | None,
    *,
    max_test_scores: int | None = None,
) -> tuple[float, ReliabilityTier, list[TestReliabilityScore], int, int]:
    """Compute full aggregates while retaining only the requested worst test scores."""
    if flaky_insights is None:
        flaky_insights = compute_flakiness_from_events(
            events,
            runs_analyzed=1,
            insights_limit=200 if max_test_scores is not None else None,
        ).insights
    insight_map = {ins.test_key: ins for ins in flaky_insights}

    grouped: dict[str, list[EventSchemaV1]] = defaultdict(list)
    for ev in events:
        if ev.status == EventStatus.SKIPPED:
            continue
        key = f"{ev.engine_name}::{ev.layer.value}::{ev.suite_name}::{ev.test_case}"
        grouped[key].append(ev)

    scores: list[TestReliabilityScore] = []
    score_heap: list[tuple[float, int, TestReliabilityScore]] = []
    score_sum = 0.0
    unreliable_count = 0
    total_score_count = len(grouped)
    for ordinal, key in enumerate(sorted(grouped)):
        evs = grouped[key]
        latest = evs[-1]
        total = len(evs)
        passed = sum(1 for e in evs if e.status == EventStatus.PASSED)
        errors = sum(1 for e in evs if e.status == EventStatus.ERROR)
        retry_passes = sum(
            1 for e in evs if e.status == EventStatus.PASSED and _event_retry_count(e) > 0
        )
        pass_rate = passed / total if total > 0 else 0.0
        ins = insight_map.get(key)
        ordered = sorted(
            evs,
            key=lambda event: (
                event.started_at,
                event_attempt_number(event),
                event.event_id,
            ),
        )
        transitions = 0
        previous_outcome: bool | None = None
        for event in ordered:
            if event.status not in {EventStatus.PASSED, EventStatus.FAILED, EventStatus.ERROR}:
                continue
            outcome = event.status == EventStatus.PASSED
            if previous_outcome is not None and previous_outcome != outcome:
                transitions += 1
            previous_outcome = outcome
        if ins is not None and ins.test_key == key:
            transitions = ins.transitions

        raw_score = pass_rate * 100.0
        reasons: list[str] = []
        if transitions > 0:
            flake_penalty = min(40.0, transitions * 15.0)
            raw_score -= flake_penalty
            reasons.append(f"{transitions} pass/fail flip(s)")
        if retry_passes > 0:
            retry_penalty = min(20.0, retry_passes * 10.0)
            raw_score -= retry_penalty
            reasons.append(f"{retry_passes} pass(es) on retry")
        if errors > 0:
            err_penalty = min(15.0, errors * 5.0)
            raw_score -= err_penalty
            reasons.append(f"{errors} runtime error(s)")

        final_score = round(max(0.0, min(100.0, raw_score)), 1)
        reason = ", ".join(reasons) if reasons else "Consistent deterministic outcome"
        score = TestReliabilityScore(
            test_key=key,
            engine_name=latest.engine_name,
            layer=latest.layer,
            score=final_score,
            tier=_tier_for_score(final_score),
            total_executions=total,
            pass_rate=round(pass_rate, 4),
            flake_transitions=transitions,
            retry_passes=retry_passes,
            reason=reason,
        )
        score_sum += final_score
        unreliable_count += score.tier == "unreliable"
        if max_test_scores is None:
            scores.append(score)
        elif max_test_scores >= 1:
            heap_item = (-final_score, -ordinal, score)
            if len(score_heap) < max_test_scores:
                heapq.heappush(score_heap, heap_item)
            elif heap_item[:2] > score_heap[0][:2]:
                heapq.heapreplace(score_heap, heap_item)

    if max_test_scores is None:
        scores.sort(key=lambda item: (item.score, item.test_key))
    else:
        scores = [item[2] for item in score_heap]
        scores.sort(key=lambda item: (item.score, item.test_key))
    overall = round(score_sum / total_score_count, 1) if total_score_count else 0.0
    return overall, _tier_for_score(overall), scores, total_score_count, unreliable_count


def analyze_change_impact(
    events: Sequence[EventSchemaV1],
    changed_files: Sequence[str] | None,
) -> list[ChangeImpactItem]:
    """Map changed file paths to impacted layers and matching tests."""
    if not changed_files:
        return []

    items: list[ChangeImpactItem] = []
    for raw_path in changed_files:
        lower = raw_path.lower()
        tokens = set(_WORD_RE.findall(lower))
        impacted_layers: list[LayerType] = []
        for layer, hints in _CHANGE_LAYER_HINTS.items():
            if any(h in lower or h in tokens for h in hints):
                impacted_layers.append(layer)
        if not impacted_layers:
            impacted_layers = [LayerType.CORE]

        matched_tests = sorted(
            {
                f"{ev.suite_name}::{ev.test_case}"
                for ev in events
                if ev.layer in impacted_layers
                or any(
                    tok in ev.test_case.lower() or tok in ev.suite_name.lower() for tok in tokens
                )
            }
        )
        covered = len(matched_tests) > 0
        note = (
            f"Covered by {len(matched_tests)} test(s) across "
            f"{', '.join(layer.value for layer in impacted_layers)}."
            if covered
            else (
                f"No executed tests matched {', '.join(layer.value for layer in impacted_layers)} "
                "for this change."
            )
        )
        items.append(
            ChangeImpactItem(
                changed_file=raw_path,
                impacted_layers=impacted_layers,
                matched_tests=matched_tests[:15],
                covered=covered,
                note=note,
            )
        )
    return items


def generate_risk_recommendations(
    events: Sequence[EventSchemaV1],
    root_causes: Sequence[RootCauseCorrelation],
    reliability_scores: Sequence[TestReliabilityScore],
    retry_analytics: RetryAnalytics,
    change_impact: Sequence[ChangeImpactItem],
    *,
    unreliable_count: int | None = None,
) -> list[QualityRecommendation]:
    """Generate ranked, deterministic action items grounded in observed run data."""
    recs: list[QualityRecommendation] = []

    cross_layer = [rc for rc in root_causes if rc.correlation_basis == "trace_id"]
    if cross_layer:
        top = cross_layer[0]
        recs.append(
            QualityRecommendation(
                priority="critical",
                category="root_cause",
                title=f"Investigate upstream {top.probable_origin_layer.value} failure cascade",
                action=(
                    f"Start triage in {top.probable_origin_layer.value} before fixing downstream "
                    f"tests; {len(top.affected_tests)} failures share one trace."
                ),
                related_items=top.affected_tests[:5],
            )
        )

    unreliable = [s for s in reliability_scores if s.tier == "unreliable"]
    total_unreliable = len(unreliable) if unreliable_count is None else unreliable_count
    if total_unreliable:
        recs.append(
            QualityRecommendation(
                priority="high",
                category="reliability",
                title=f"Stabilize {total_unreliable} unreliable test(s)",
                action=(
                    "Review assertions, test data isolation, and timeouts for tests "
                    "scoring below 50 on the Reliability Index."
                ),
                related_items=[s.test_key for s in unreliable[:5]],
            )
        )

    if retry_analytics.passed_on_retry > 0:
        recs.append(
            QualityRecommendation(
                priority="medium",
                category="retries",
                title=f"Review {retry_analytics.passed_on_retry} test(s) passing only on retry",
                action=(
                    "First-pass yield is below eventual pass rate. Hidden retries mask "
                    "intermittent race conditions or slow endpoints."
                ),
                related_items=retry_analytics.retried_tests[:5],
            )
        )

    missing_ev = sorted(
        {
            f"{ev.suite_name}::{ev.test_case}"
            for ev in events
            if ev.status in (EventStatus.FAILED, EventStatus.ERROR) and not ev.evidence
        }
    )
    if missing_ev:
        recs.append(
            QualityRecommendation(
                priority="medium",
                category="observability",
                title=f"Attach diagnostic evidence to {len(missing_ev)} failing test(s)",
                action=(
                    "Enable screenshots, logs, or network capture so CI failures can be "
                    "triaged without re-running locally."
                ),
                related_items=missing_ev[:5],
            )
        )

    uncovered = [c.changed_file for c in change_impact if not c.covered]
    if uncovered:
        recs.append(
            QualityRecommendation(
                priority="high",
                category="coverage",
                title=f"Add tests covering {len(uncovered)} changed file(s)",
                action="No executed tests matched the layers touched by these changed files.",
                related_items=uncovered[:5],
            )
        )

    priority_rank = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    recs.sort(key=lambda r: (priority_rank[r.priority], r.category, r.title))
    return recs


def build_quality_intelligence(
    events: Sequence[EventSchemaV1],
    *,
    historical_events: Sequence[EventSchemaV1] | None = None,
    changed_files: Sequence[str] | None = None,
) -> QualityIntelligenceReport:
    """Build the complete Phase 2 Quality Intelligence report."""
    history = list(historical_events) if historical_events is not None else list(events)
    test_reliability_limit = 200
    flaky_insights = compute_flakiness_from_events(
        history,
        runs_analyzed=1,
        insights_limit=test_reliability_limit,
    ).insights
    overall_score, tier, rel_scores, score_count, unreliable_count = _compute_reliability_scores(
        events,
        flaky_insights,
        max_test_scores=test_reliability_limit,
    )
    root_causes = correlate_root_causes(events)
    retry_analytics = compute_retry_analytics(events)
    change_impact = analyze_change_impact(events, changed_files)
    recs = generate_risk_recommendations(
        events,
        root_causes,
        rel_scores,
        retry_analytics,
        change_impact,
        unreliable_count=unreliable_count,
    )
    return QualityIntelligenceReport(
        overall_reliability_index=overall_score,
        reliability_tier=tier,
        root_causes=root_causes,
        test_reliability=rel_scores,
        test_reliability_limit=test_reliability_limit,
        test_reliability_truncated=score_count > len(rel_scores),
        retry_analytics=retry_analytics,
        change_impact=change_impact,
        recommendations=recs,
    )
