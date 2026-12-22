"""Deterministic run reports, failure clustering, and cross-layer trace correlation."""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal, cast

from pydantic import Field

from qamesh.core.config.loader import redact_secrets, redact_text
from qamesh.core.events.redaction import (
    redact_event,
    redact_path,
    redact_run,
    resolve_evidence_file,
)
from qamesh.core.events.schema_v1 import (
    EVENT_SCHEMA_VERSION,
    EventSchemaV1,
    EventStatus,
    EvidenceKind,
    EvidenceRef,
    LayerType,
    RunRecord,
    RunStatus,
    StrictSchemaModel,
)
from qamesh.core.events.trace import format_traceparent, is_valid_span_id, is_valid_trace_id
from qamesh.core.execution.context import compute_file_sha256
from qamesh.core.reporting.decision_support import (
    DecisionSupportReport,
    ReleaseDecision,
    ReleaseGatePolicy,
    build_decision_support,
)
from qamesh.core.reporting.domain_intelligence import (
    DomainIntelligenceReport,
    build_domain_intelligence,
)
from qamesh.core.reporting.intelligence import (
    QualityIntelligenceReport,
    build_quality_intelligence,
)
from qamesh.core.reporting.requirements_inventory import RequirementInventory
from qamesh.core.storage.base import RunStore


class LayerSummary(StrictSchemaModel):
    """Aggregated outcome metrics for a single testing layer."""

    layer: LayerType
    total: int = Field(ge=0)
    passed: int = Field(ge=0)
    failed: int = Field(ge=0)
    skipped: int = Field(ge=0)
    error: int = Field(ge=0)
    warn: int = Field(ge=0)
    duration_ms: float = Field(ge=0.0)


ReadinessStatus = Literal["ready", "ready_with_warnings", "not_ready", "inconclusive"]
GateStatus = Literal["pass", "warn", "fail", "inconclusive"]
EvidenceCompletenessStatus = Literal["complete", "partial", "missing", "not_applicable"]
ClusterSeverity = Literal["blocker", "high", "medium"]
HistoryConfidence = Literal["insufficient", "low", "moderate", "high"]


class FailureCluster(StrictSchemaModel):
    """Deterministic grouping of failed/errored events sharing an error_fingerprint."""

    fingerprint: str
    error_type: str
    message: str
    count: int = Field(ge=1)
    severity: ClusterSeverity = "high"
    engines: list[str]
    layers: list[LayerType]
    test_cases: list[str]
    evidence_paths: list[str]
    is_new: bool | None = None
    first_seen_run_id: str | None = None
    occurrences_across_runs: int = Field(default=1, ge=1)


class EvidenceCompleteness(StrictSchemaModel):
    """Tracks whether test events—especially failures—include diagnostic evidence."""

    status: EvidenceCompletenessStatus
    total_events: int = Field(ge=0)
    events_with_evidence: int = Field(ge=0)
    failed_events: int = Field(ge=0)
    failed_events_with_evidence: int = Field(ge=0)
    failed_events_missing_evidence: int = Field(ge=0)
    overall_coverage_pct: float = Field(ge=0.0, le=100.0)
    failure_coverage_pct: float = Field(ge=0.0, le=100.0)
    missing_evidence_tests: list[str] = Field(default_factory=list[str])
    by_kind: dict[str, int] = Field(default_factory=dict[str, int])


class ReadinessGate(StrictSchemaModel):
    """Single deterministic release readiness gate with explicit explanation."""

    gate_id: str
    name: str
    status: GateStatus
    actual: str
    threshold: str
    explanation: str


class QualityReadiness(StrictSchemaModel):
    """Deterministic release readiness verdict and explicit gate breakdown."""

    status: ReadinessStatus
    headline: str
    summary: str
    executed_events: int = Field(ge=0)
    executed_pass_rate: float = Field(ge=0.0, le=1.0)
    gates: list[ReadinessGate] = Field(default_factory=list[ReadinessGate])


class ExecutiveSummary(StrictSchemaModel):
    """Concise, decision-ready executive summary for a single test run."""

    verdict: str
    readiness_status: ReadinessStatus
    headline: str
    executed_events: int = Field(ge=0)
    skipped_events: int = Field(ge=0)
    warn_events: int = Field(ge=0)
    executed_pass_rate: float = Field(ge=0.0, le=1.0)
    total_duration_ms: float = Field(ge=0.0)
    p95_duration_ms: float = Field(ge=0.0)
    active_layers: list[str] = Field(default_factory=list[str])
    failure_cluster_count: int = Field(ge=0)
    top_blocker: str | None = None
    evidence_status: EvidenceCompletenessStatus
    takeaways: list[str] = Field(default_factory=list[str])


class RegressionSummary(StrictSchemaModel):
    """Deterministic comparison between a target run and a baseline/previous run."""

    baseline_run_id: str
    new_regressions: list[str] = Field(default_factory=list[str])
    fixes_verified: list[str] = Field(default_factory=list[str])
    persisting_failures: list[str] = Field(default_factory=list[str])
    added_tests: list[str] = Field(default_factory=list[str])
    removed_tests: list[str] = Field(default_factory=list[str])
    duration_regressions: list[dict[str, Any]] = Field(default_factory=list[dict[str, Any]])
    pass_rate_delta: float = 0.0
    duration_delta_ms: float = 0.0
    summary_text: str = ""


class TraceSpanSummary(StrictSchemaModel):
    """Normalized span entry for cross-layer trace correlation views."""

    event_id: str
    run_id: str
    trace_id: str
    span_id: str
    parent_span_id: str | None = None
    engine_name: str
    layer: LayerType
    suite_name: str
    test_case: str
    status: EventStatus
    duration_ms: float
    traceparent: str
    evidence: list[EvidenceRef] = Field(default_factory=list[EvidenceRef])
    error_fingerprint: str | None = None
    correlated_traceparents: list[str] = Field(default_factory=list[str])


class RunReport(StrictSchemaModel):
    """Deterministic report summarizing a single RunRecord and its events."""

    schema_version: Literal["1.0.0"] = EVENT_SCHEMA_VERSION
    run: RunRecord
    layers: list[LayerSummary]
    failure_clusters: list[FailureCluster]
    spans: list[TraceSpanSummary]
    evidence_count: int = Field(ge=0)
    evidence_by_kind: dict[str, int]
    evidence_completeness: EvidenceCompleteness | None = None
    quality_readiness: QualityReadiness | None = None
    executive_summary: ExecutiveSummary | None = None
    regression_summary: RegressionSummary | None = None
    quality_intelligence: QualityIntelligenceReport | None = None
    domain_intelligence: DomainIntelligenceReport | None = None
    decision_support: DecisionSupportReport | None = None


class TraceReport(StrictSchemaModel):
    """Cross-run and cross-layer correlation report for a W3C trace_id."""

    schema_version: Literal["1.0.0"] = EVENT_SCHEMA_VERSION
    trace_id: str
    runs: list[RunRecord]
    total_events: int = Field(ge=0)
    layers: list[LayerSummary]
    failure_clusters: list[FailureCluster]
    spans: list[TraceSpanSummary]
    evidence_count: int = Field(ge=0)
    evidence_by_kind: dict[str, int]


def load_run_events(store: RunStore, run: RunRecord) -> list[EventSchemaV1]:
    """Load events for a run, expanding optional merged-run lineage deterministically."""
    lineage = run.metadata.get("merged_from_runs")
    lineage_values = cast(list[Any], lineage) if isinstance(lineage, list) else []
    run_ids: list[str] = [item for item in lineage_values if isinstance(item, str)] or [run.run_id]
    events: list[EventSchemaV1] = []
    seen: set[str] = set()
    for run_id in run_ids:
        for event in store.list_events(run_id):
            if event.event_id not in seen:
                seen.add(event.event_id)
                events.append(event)
    return events


def _summarize_layers(events: Sequence[EventSchemaV1]) -> list[LayerSummary]:
    grouped: dict[LayerType, list[EventSchemaV1]] = defaultdict(list)
    for event in events:
        grouped[event.layer].append(event)

    summaries: list[LayerSummary] = []
    for layer in sorted(grouped.keys(), key=lambda item: item.value):
        items = grouped[layer]
        summaries.append(
            LayerSummary(
                layer=layer,
                total=len(items),
                passed=sum(1 for ev in items if ev.status == EventStatus.PASSED),
                failed=sum(1 for ev in items if ev.status == EventStatus.FAILED),
                skipped=sum(1 for ev in items if ev.status == EventStatus.SKIPPED),
                error=sum(1 for ev in items if ev.status == EventStatus.ERROR),
                warn=sum(1 for ev in items if ev.status == EventStatus.WARN),
                duration_ms=round(sum(ev.duration_ms or 0.0 for ev in items), 3),
            )
        )
    return summaries


def _classify_cluster_severity(count: int, has_error_status: bool) -> ClusterSeverity:
    if has_error_status or count >= 3:
        return "blocker"
    if count >= 2:
        return "high"
    return "medium"


def _compute_p95(values: Sequence[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, round(0.95 * (len(ordered) - 1))))
    return round(float(ordered[idx]), 3)


def _compute_executed_rate(passed: int, executed: int) -> float:
    return round(passed / executed, 4) if executed > 0 else 0.0


def _classify_history_confidence(total_runs: int) -> tuple[HistoryConfidence, str]:
    if total_runs < 2:
        return (
            "insufficient",
            "Only 1 run recorded (or none). Need at least 2 runs to detect regressions or trends.",
        )
    if total_runs < 5:
        return (
            "low",
            f"Based on {total_runs} runs. Collect 5+ runs for reliable baseline trends.",
        )
    if total_runs < 10:
        return (
            "moderate",
            f"Based on {total_runs} runs. Good directional signal; 10+ runs recommended.",
        )
    return (
        "high",
        f"Based on {total_runs} runs. Strong historical baseline.",
    )


def compute_evidence_completeness(
    events: Sequence[EventSchemaV1],
    evidence_by_kind: dict[str, int] | None = None,
) -> EvidenceCompleteness:
    """Measure diagnostic evidence coverage across all events and failed/errored events."""
    total = len(events)
    with_ev = sum(1 for ev in events if len(ev.evidence) > 0)
    failed_evs = [ev for ev in events if ev.status in (EventStatus.FAILED, EventStatus.ERROR)]
    failed_total = len(failed_evs)
    failed_with_ev = sum(1 for ev in failed_evs if len(ev.evidence) > 0)
    failed_missing = failed_total - failed_with_ev
    missing_tests = sorted(
        {f"{ev.suite_name}::{ev.test_case}" for ev in failed_evs if len(ev.evidence) == 0}
    )

    overall_pct = round((with_ev / total) * 100.0, 1) if total > 0 else 0.0
    if failed_total == 0:
        failure_pct = 100.0
        status: EvidenceCompletenessStatus = "complete" if total > 0 else "not_applicable"
    else:
        failure_pct = round((failed_with_ev / failed_total) * 100.0, 1)
        if failed_with_ev == failed_total:
            status = "complete"
        elif failed_with_ev > 0:
            status = "partial"
        else:
            status = "missing"

    if evidence_by_kind is None:
        _, kinds = _count_evidence(events)
    else:
        kinds = dict(evidence_by_kind)

    return EvidenceCompleteness(
        status=status,
        total_events=total,
        events_with_evidence=with_ev,
        failed_events=failed_total,
        failed_events_with_evidence=failed_with_ev,
        failed_events_missing_evidence=failed_missing,
        overall_coverage_pct=overall_pct,
        failure_coverage_pct=failure_pct,
        missing_evidence_tests=missing_tests,
        by_kind=kinds,
    )


def evaluate_quality_readiness(
    run: RunRecord,
    events: Sequence[EventSchemaV1],
    evidence_completeness: EvidenceCompleteness,
    *,
    historical_run_count: int = 1,
) -> QualityReadiness:
    """Evaluate deterministic release readiness gates with explicit explanations."""
    total = len(events) if events else run.total_events
    if events:
        passed = sum(1 for ev in events if ev.status == EventStatus.PASSED)
        failed = sum(1 for ev in events if ev.status == EventStatus.FAILED)
        errored = sum(1 for ev in events if ev.status == EventStatus.ERROR)
        skipped = sum(1 for ev in events if ev.status == EventStatus.SKIPPED)
        warned = sum(1 for ev in events if ev.status == EventStatus.WARN)
    else:
        passed = run.passed_events
        failed = run.failed_events
        errored = run.error_events
        skipped = run.skipped_events
        warned = 0

    executed = max(0, total - skipped)
    executed_pass_rate = _compute_executed_rate(passed, executed)
    gates: list[ReadinessGate] = []

    # 1. Execution completeness gate
    if executed == 0:
        gates.append(
            ReadinessGate(
                gate_id="execution_completeness",
                name="Execution Completeness",
                status="inconclusive",
                actual=f"{executed} executed ({skipped} skipped)",
                threshold=">= 1 executed test",
                explanation=(
                    "No executable tests ran (all skipped or empty run). Cannot assess quality."
                ),
            )
        )
    elif skipped > 0 and skipped / max(1, total) > 0.30:
        gates.append(
            ReadinessGate(
                gate_id="execution_completeness",
                name="Execution Completeness",
                status="warn",
                actual=f"{executed}/{total} executed ({skipped} skipped)",
                threshold="<= 30% skipped",
                explanation=(
                    f"More than 30% of tests were skipped ({skipped}/{total}). Verify coverage."
                ),
            )
        )
    else:
        gates.append(
            ReadinessGate(
                gate_id="execution_completeness",
                name="Execution Completeness",
                status="pass",
                actual=f"{executed}/{total} executed",
                threshold=">= 1 executed, <= 30% skipped",
                explanation="Sufficient tests executed to evaluate run quality.",
            )
        )

    # 2. Failure & error outcome gate
    bad_count = failed + errored
    if executed == 0:
        gates.append(
            ReadinessGate(
                gate_id="execution_outcome",
                name="Zero Failures & Errors",
                status="inconclusive",
                actual="N/A",
                threshold="0 failed, 0 errors",
                explanation="No tests executed, so failure outcome cannot be determined.",
            )
        )
    elif bad_count > 0:
        gates.append(
            ReadinessGate(
                gate_id="execution_outcome",
                name="Zero Failures & Errors",
                status="fail",
                actual=f"{failed} failed, {errored} error(s)",
                threshold="0 failed, 0 errors",
                explanation=f"{bad_count} test(s) failed or errored and block release readiness.",
            )
        )
    else:
        gates.append(
            ReadinessGate(
                gate_id="execution_outcome",
                name="Zero Failures & Errors",
                status="pass",
                actual="0 failed, 0 errors",
                threshold="0 failed, 0 errors",
                explanation=(
                    "All executed tests passed without assertion failures or runtime errors."
                ),
            )
        )

    # 3. Executed pass rate gate (excludes skipped tests)
    if executed == 0:
        gates.append(
            ReadinessGate(
                gate_id="executed_pass_rate",
                name="Executed Pass Rate",
                status="inconclusive",
                actual="N/A",
                threshold="100% (executed)",
                explanation="Excluded skipped tests; 0 executable tests ran.",
            )
        )
    elif executed_pass_rate >= 1.0:
        gates.append(
            ReadinessGate(
                gate_id="executed_pass_rate",
                name="Executed Pass Rate",
                status="pass",
                actual=f"{round(executed_pass_rate * 100.0, 1)}%",
                threshold="100% (excludes skipped)",
                explanation="Every executed test passed (skipped tests excluded from denominator).",
            )
        )
    elif executed_pass_rate >= 0.90:
        gates.append(
            ReadinessGate(
                gate_id="executed_pass_rate",
                name="Executed Pass Rate",
                status="fail",
                actual=f"{round(executed_pass_rate * 100.0, 1)}%",
                threshold="100% (excludes skipped)",
                explanation=(
                    f"Executed pass rate is {round(executed_pass_rate * 100.0, 1)}% "
                    f"({passed}/{executed})."
                ),
            )
        )
    else:
        gates.append(
            ReadinessGate(
                gate_id="executed_pass_rate",
                name="Executed Pass Rate",
                status="fail",
                actual=f"{round(executed_pass_rate * 100.0, 1)}%",
                threshold="100% (excludes skipped)",
                explanation=(
                    f"Executed pass rate dropped to {round(executed_pass_rate * 100.0, 1)}% "
                    f"({passed}/{executed})."
                ),
            )
        )

    # 4. Evidence completeness gate for failures
    if evidence_completeness.failed_events == 0:
        gates.append(
            ReadinessGate(
                gate_id="evidence_completeness",
                name="Failure Evidence Completeness",
                status="pass" if executed > 0 else "inconclusive",
                actual="No failures",
                threshold="100% of failures have evidence",
                explanation=(
                    "No failing tests required diagnostic artifacts."
                    if executed > 0
                    else "No tests executed."
                ),
            )
        )
    elif evidence_completeness.failed_events_missing_evidence == 0:
        gates.append(
            ReadinessGate(
                gate_id="evidence_completeness",
                name="Failure Evidence Completeness",
                status="pass",
                actual=f"{evidence_completeness.failure_coverage_pct}%",
                threshold="100% of failures have evidence",
                explanation="Every failed/errored test has diagnostic evidence attached.",
            )
        )
    else:
        gates.append(
            ReadinessGate(
                gate_id="evidence_completeness",
                name="Failure Evidence Completeness",
                status="warn",
                actual=(
                    f"{evidence_completeness.failure_coverage_pct}% "
                    f"({evidence_completeness.failed_events_missing_evidence} missing)"
                ),
                threshold="100% of failures have evidence",
                explanation=(
                    f"{evidence_completeness.failed_events_missing_evidence} failing test(s) lack "
                    "screenshots, logs, or network evidence, which slows root-cause triage."
                ),
            )
        )

    # 5. Warnings gate
    if warned > 0:
        gates.append(
            ReadinessGate(
                gate_id="warnings",
                name="Non-Blocking Warnings",
                status="warn",
                actual=f"{warned} warning(s)",
                threshold="0 warnings",
                explanation=(
                    f"{warned} test(s) emitted warnings that should be reviewed before release."
                ),
            )
        )

    # 6. Historical confidence gate
    conf, note = _classify_history_confidence(historical_run_count)
    gates.append(
        ReadinessGate(
            gate_id="historical_confidence",
            name="Historical Baseline Confidence",
            status="inconclusive"
            if conf == "insufficient"
            else ("warn" if conf == "low" else "pass"),
            actual=f"{historical_run_count} run(s) ({conf})",
            threshold=">= 5 runs",
            explanation=note,
        )
    )

    has_fail = any(g.status == "fail" for g in gates)
    has_warn = any(g.status == "warn" for g in gates)
    if executed == 0:
        status: ReadinessStatus = "inconclusive"
        headline = "INCONCLUSIVE — No executable tests ran."
        summary = "Add runnable tests or verify why all tests were skipped."
    elif has_fail:
        status = "not_ready"
        headline = f"NOT READY — {bad_count} failing/errored test(s) block release."
        summary = (
            f"Executed pass rate: {round(executed_pass_rate * 100.0, 1)}% ({passed}/{executed})."
        )
    elif has_warn:
        status = "ready_with_warnings"
        headline = "READY WITH WARNINGS — All executed tests passed; review warnings."
        summary = f"Executed pass rate: 100% ({passed}/{executed})."
    else:
        status = "ready"
        headline = "READY — All quality readiness gates passed."
        summary = f"Executed pass rate: 100% ({passed}/{executed})."

    return QualityReadiness(
        status=status,
        headline=headline,
        summary=summary,
        executed_events=executed,
        executed_pass_rate=executed_pass_rate,
        gates=gates,
    )


def build_executive_summary(
    run: RunRecord,
    events: Sequence[EventSchemaV1],
    layers: Sequence[LayerSummary],
    failure_clusters: Sequence[FailureCluster],
    evidence_completeness: EvidenceCompleteness,
    readiness: QualityReadiness,
) -> ExecutiveSummary:
    """Build a concise decision-oriented executive summary for a single run."""
    durations = [float(ev.duration_ms) for ev in events if ev.duration_ms is not None]
    p95_ms = _compute_p95(durations)
    skipped = (
        sum(1 for ev in events if ev.status == EventStatus.SKIPPED)
        if events
        else run.skipped_events
    )
    warned = sum(1 for ev in events if ev.status == EventStatus.WARN)
    top_blocker = None
    if failure_clusters:
        top = failure_clusters[0]
        top_blocker = f"{top.error_type}: {top.message} ({top.count}x)"

    takeaways: list[str] = [readiness.headline]
    if top_blocker:
        takeaways.append(f"Top blocker: {top_blocker}")
    if evidence_completeness.failed_events_missing_evidence > 0:
        takeaways.append(
            f"Evidence gap: {evidence_completeness.failed_events_missing_evidence} "
            "failing test(s) missing artifacts."
        )
    if skipped > 0:
        pct = round(readiness.executed_pass_rate * 100.0, 1)
        takeaways.append(f"Excluded {skipped} skipped test(s) from executed pass rate ({pct}%).")
    if warned > 0:
        takeaways.append(f"{warned} test(s) reported non-blocking warnings.")

    return ExecutiveSummary(
        verdict=run.status.value.upper(),
        readiness_status=readiness.status,
        headline=readiness.headline,
        executed_events=readiness.executed_events,
        skipped_events=skipped,
        warn_events=warned,
        executed_pass_rate=readiness.executed_pass_rate,
        total_duration_ms=round(float(run.duration_ms or 0.0), 3),
        p95_duration_ms=p95_ms,
        active_layers=[ls.layer.value for ls in layers],
        failure_cluster_count=len(failure_clusters),
        top_blocker=top_blocker,
        evidence_status=evidence_completeness.status,
        takeaways=takeaways,
    )


def build_regression_summary(
    baseline_run: RunRecord,
    baseline_events: Sequence[EventSchemaV1],
    target_run: RunRecord,
    target_events: Sequence[EventSchemaV1],
) -> RegressionSummary:
    """Compare target run against a baseline/previous run deterministically."""

    def _key(ev: EventSchemaV1) -> str:
        return f"{ev.engine_name}::{ev.suite_name}::{ev.test_case}"

    def _dedup_and_latest(evs: Sequence[EventSchemaV1]) -> dict[str, EventSchemaV1]:
        seen_ids: set[str] = set()
        latest: dict[str, EventSchemaV1] = {}
        for ev in sorted(evs, key=lambda e: (e.started_at, e.event_id)):
            if ev.event_id in seen_ids:
                continue
            seen_ids.add(ev.event_id)
            latest[_key(ev)] = ev
        return latest

    base_map = _dedup_and_latest(baseline_events)
    tgt_map = _dedup_and_latest(target_events)
    bad = {EventStatus.FAILED, EventStatus.ERROR}

    new_regs: list[str] = []
    fixes: list[str] = []
    persisting: list[str] = []
    added: list[str] = []
    removed: list[str] = []
    dur_regs: list[dict[str, Any]] = []

    for key in sorted(set(base_map) | set(tgt_map)):
        b_ev = base_map.get(key)
        t_ev = tgt_map.get(key)
        if b_ev is None and t_ev is not None:
            added.append(key)
            if t_ev.status in bad:
                new_regs.append(key)
        elif t_ev is None and b_ev is not None:
            removed.append(key)
        elif b_ev is not None and t_ev is not None:
            if b_ev.status not in bad and t_ev.status in bad:
                new_regs.append(key)
            elif b_ev.status in bad and t_ev.status == EventStatus.PASSED:
                fixes.append(key)
            elif b_ev.status in bad and t_ev.status in bad:
                persisting.append(key)
            b_dur = float(b_ev.duration_ms or 0.0)
            t_dur = float(t_ev.duration_ms or 0.0)
            delta = round(t_dur - b_dur, 3)
            if delta > 200.0 and (b_dur == 0.0 or (delta / max(b_dur, 1.0)) >= 0.20):
                dur_regs.append(
                    {
                        "test_key": key,
                        "baseline_ms": b_dur,
                        "target_ms": t_dur,
                        "delta_ms": delta,
                    }
                )

    if base_map:
        b_passed = sum(1 for ev in base_map.values() if ev.status == EventStatus.PASSED)
        b_exec = sum(1 for ev in base_map.values() if ev.status != EventStatus.SKIPPED)
    else:
        b_passed = baseline_run.passed_events
        b_exec = max(0, baseline_run.total_events - baseline_run.skipped_events)

    if tgt_map:
        t_passed = sum(1 for ev in tgt_map.values() if ev.status == EventStatus.PASSED)
        t_exec = sum(1 for ev in tgt_map.values() if ev.status != EventStatus.SKIPPED)
    else:
        t_passed = target_run.passed_events
        t_exec = max(0, target_run.total_events - target_run.skipped_events)

    b_rate = _compute_executed_rate(b_passed, b_exec)
    t_rate = _compute_executed_rate(t_passed, t_exec)
    rate_delta = round(t_rate - b_rate, 4)
    dur_delta = round(
        float(target_run.duration_ms or 0.0) - float(baseline_run.duration_ms or 0.0), 3
    )

    parts: list[str] = []
    if new_regs:
        parts.append(f"{len(new_regs)} new regression(s)")
    if fixes:
        parts.append(f"{len(fixes)} fix(es) verified")
    if persisting:
        parts.append(f"{len(persisting)} persisting failure(s)")
    if dur_regs:
        parts.append(f"{len(dur_regs)} slower test(s) (> +200 ms)")
    summary_text = f"vs {baseline_run.run_id}: " + (
        ", ".join(parts) if parts else "no status regressions"
    )

    return RegressionSummary(
        baseline_run_id=baseline_run.run_id,
        new_regressions=new_regs,
        fixes_verified=fixes,
        persisting_failures=persisting,
        added_tests=added,
        removed_tests=removed,
        duration_regressions=dur_regs,
        pass_rate_delta=rate_delta,
        duration_delta_ms=dur_delta,
        summary_text=summary_text,
    )


def _build_failure_clusters(events: Sequence[EventSchemaV1]) -> list[FailureCluster]:
    buckets: dict[str, list[EventSchemaV1]] = defaultdict(list)
    for event in events:
        if event.status not in (EventStatus.FAILED, EventStatus.ERROR):
            continue
        fingerprint = (
            event.error_fingerprint or f"unclassified:{event.engine_name}:{event.test_case}"
        )
        buckets[fingerprint].append(event)

    clusters: list[FailureCluster] = []
    for fingerprint, items in buckets.items():
        first_err = next((ev.error for ev in items if ev.error is not None), None)
        error_type = first_err.error_type if first_err else "Failure"
        raw_message = first_err.message if first_err else "Test failed without structured error"
        message = redact_text(raw_message)
        evidence_paths = sorted({redact_path(ref.path) for ev in items for ref in ev.evidence})
        has_err_status = any(ev.status == EventStatus.ERROR for ev in items)
        clusters.append(
            FailureCluster(
                fingerprint=fingerprint,
                error_type=error_type,
                message=message,
                count=len(items),
                severity=_classify_cluster_severity(len(items), has_err_status),
                engines=sorted({ev.engine_name for ev in items}),
                layers=sorted({ev.layer for ev in items}, key=lambda item: item.value),
                test_cases=sorted({f"{ev.suite_name}::{ev.test_case}" for ev in items}),
                evidence_paths=evidence_paths,
            )
        )
    clusters.sort(key=lambda item: (-item.count, item.fingerprint))
    return clusters


def _resolve_traceparent(event: EventSchemaV1) -> str:
    raw = event.metadata.get("traceparent")
    if isinstance(raw, str) and raw:
        return raw
    if is_valid_trace_id(event.trace_id) and is_valid_span_id(event.span_id):
        return format_traceparent(event.trace_id, event.span_id)
    return f"00-{event.trace_id}-{event.span_id}-01"


def _extract_correlated_traceparents(event: EventSchemaV1) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    raw_list = event.metadata.get("correlated_traceparents")
    if isinstance(raw_list, list):
        items = cast(list[object], raw_list)
        for item in items:
            if isinstance(item, str) and item and item not in seen:
                seen.add(item)
                found.append(item)
    return found


def _build_span_summaries(events: Sequence[EventSchemaV1]) -> list[TraceSpanSummary]:
    ordered = sorted(events, key=lambda ev: (ev.started_at, ev.engine_name, ev.test_case))
    return [
        TraceSpanSummary(
            event_id=ev.event_id,
            run_id=ev.run_id,
            trace_id=ev.trace_id,
            span_id=ev.span_id,
            parent_span_id=ev.parent_span_id,
            engine_name=ev.engine_name,
            layer=ev.layer,
            suite_name=ev.suite_name,
            test_case=ev.test_case,
            status=ev.status,
            duration_ms=ev.duration_ms if ev.duration_ms is not None else 0.0,
            traceparent=_resolve_traceparent(ev),
            evidence=list(ev.evidence),
            error_fingerprint=ev.error_fingerprint,
            correlated_traceparents=_extract_correlated_traceparents(ev),
        )
        for ev in ordered
    ]


def _count_evidence(events: Sequence[EventSchemaV1]) -> tuple[int, dict[str, int]]:
    counts: dict[str, int] = defaultdict(int)
    total = 0
    for ev in events:
        for ref in ev.evidence:
            total += 1
            counts[ref.kind.value] += 1
    return total, {k: counts[k] for k in sorted(counts)}


def _readiness_from_canonical_decision(
    decision: ReleaseDecision,
    *,
    executed_events: int,
    executed_pass_rate: float,
) -> QualityReadiness:
    """Project canonical ReleaseDecision into QualityReadiness so surfaces never diverge."""
    status_map: dict[str, ReadinessStatus] = {
        "GO": "ready",
        "GO_WITH_CONDITIONS": "ready_with_warnings",
        "NO_GO": "not_ready",
        "INCONCLUSIVE": "inconclusive",
    }
    r_status: ReadinessStatus = status_map.get(decision.decision, "inconclusive")
    gates = [
        ReadinessGate(
            gate_id=g.gate_id,
            name=g.name,
            status=g.status,
            actual=g.actual,
            threshold=g.target,
            explanation=g.explanation,
        )
        for g in decision.gates
    ]
    return QualityReadiness(
        status=r_status,
        headline=decision.summary,
        summary=(
            f"Executed pass rate: {round(executed_pass_rate * 100.0, 1)}% "
            f"({executed_events} executed)."
            if executed_events > 0
            else "No executable tests ran."
        ),
        executed_events=executed_events,
        executed_pass_rate=executed_pass_rate,
        gates=gates,
    )


def build_run_report(
    run: RunRecord,
    events: Sequence[EventSchemaV1],
    *,
    baseline_run: RunRecord | None = None,
    baseline_events: Sequence[EventSchemaV1] | None = None,
    historical_run_count: int = 1,
    changed_files: Sequence[str] | None = None,
    expected_requirements: Sequence[str] | None = None,
    requirements_inventory: RequirementInventory | None = None,
    expected_layers: Sequence[LayerType] | None = None,
    release_policy: ReleaseGatePolicy | None = None,
) -> RunReport:
    """Build a deterministic structured report for a single run."""
    safe_run = redact_run(run)
    safe_events = [redact_event(ev, sanitize_paths=True) for ev in events]
    layers = _summarize_layers(safe_events)
    clusters = _build_failure_clusters(safe_events)
    evidence_count, evidence_by_kind = _count_evidence(safe_events)
    completeness = compute_evidence_completeness(safe_events, evidence_by_kind)
    regression: RegressionSummary | None = None
    hist_events: list[EventSchemaV1] | None = None
    if baseline_run is not None and baseline_events is not None:
        safe_base_events = [redact_event(ev, sanitize_paths=True) for ev in baseline_events]
        hist_events = [*safe_base_events, *safe_events]
        regression = build_regression_summary(
            redact_run(baseline_run),
            safe_base_events,
            safe_run,
            safe_events,
        )
        base_fps = {
            ev.error_fingerprint or f"unclassified:{ev.engine_name}:{ev.test_case}"
            for ev in safe_base_events
            if ev.status in (EventStatus.FAILED, EventStatus.ERROR)
        }
        updated_clusters: list[FailureCluster] = []
        for cl in clusters:
            is_new = cl.fingerprint not in base_fps
            updated_clusters.append(
                cl.model_copy(
                    update={
                        "is_new": is_new,
                        "first_seen_run_id": safe_run.run_id if is_new else baseline_run.run_id,
                    }
                )
            )
        clusters = updated_clusters

    intelligence = build_quality_intelligence(
        safe_events,
        historical_events=hist_events,
        changed_files=changed_files,
    )
    domain_intel = build_domain_intelligence(
        safe_events,
        baseline_events=(
            [redact_event(ev, sanitize_paths=True) for ev in baseline_events]
            if baseline_events is not None
            else None
        ),
    )
    if safe_events:
        passed_cnt = sum(1 for ev in safe_events if ev.status == EventStatus.PASSED)
        skipped_cnt = sum(1 for ev in safe_events if ev.status == EventStatus.SKIPPED)
        executed_cnt = max(0, len(safe_events) - skipped_cnt)
    else:
        passed_cnt = safe_run.passed_events
        executed_cnt = max(0, safe_run.total_events - safe_run.skipped_events)
    executed_rate = _compute_executed_rate(passed_cnt, executed_cnt)

    # REM-027: Single canonical release-readiness evaluation shared by all report surfaces.
    decision_sup = build_decision_support(
        safe_events,
        historical_run_count=historical_run_count,
        executed_pass_rate=executed_rate,
        expected_requirements=expected_requirements,
        requirements_inventory=requirements_inventory,
        expected_layers=expected_layers,
        release_policy=release_policy,
        quality_intelligence=intelligence,
        domain_intelligence=domain_intel,
    )
    readiness = _readiness_from_canonical_decision(
        decision_sup.release_decision,
        executed_events=executed_cnt,
        executed_pass_rate=executed_rate,
    )
    exec_summary = build_executive_summary(
        safe_run,
        safe_events,
        layers,
        clusters,
        completeness,
        readiness,
    )
    return RunReport(
        run=safe_run,
        layers=layers,
        failure_clusters=clusters,
        spans=_build_span_summaries(safe_events),
        evidence_count=evidence_count,
        evidence_by_kind=evidence_by_kind,
        evidence_completeness=completeness,
        quality_readiness=readiness,
        executive_summary=exec_summary,
        regression_summary=regression,
        quality_intelligence=intelligence,
        domain_intelligence=domain_intel,
        decision_support=decision_sup,
    )


def build_trace_report(
    trace_id: str,
    runs: Sequence[RunRecord],
    events: Sequence[EventSchemaV1],
) -> TraceReport:
    """Build a deterministic cross-layer trace correlation report."""
    safe_runs = [redact_run(r) for r in runs]
    safe_events = [redact_event(ev, sanitize_paths=True) for ev in events]
    evidence_count, evidence_by_kind = _count_evidence(safe_events)
    return TraceReport(
        trace_id=trace_id,
        runs=safe_runs,
        total_events=len(safe_events),
        layers=_summarize_layers(safe_events),
        failure_clusters=_build_failure_clusters(safe_events),
        spans=_build_span_summaries(safe_events),
        evidence_count=evidence_count,
        evidence_by_kind=evidence_by_kind,
    )


def format_run_report_text(report: RunReport) -> str:
    """Render a deterministic plain-text CLI report for a run."""
    run = report.run
    lines: list[str] = [
        f"QAMesh Run Report: {run.run_id} [{run.status.value.upper()}]",
        f"Project:   {run.project_name} ({run.environment})",
        f"Trace ID:  {run.trace_id}",
        f"Engines:   {', '.join(run.engines) or '(none)'}",
        f"Duration:  {run.duration_ms if run.duration_ms is not None else 0.0}ms",
        (
            f"Summary:   total={run.total_events} passed={run.passed_events} "
            f"failed={run.failed_events} skipped={run.skipped_events} error={run.error_events}"
        ),
        f"Evidence:  total={report.evidence_count}",
    ]
    if report.evidence_by_kind:
        kinds_str = ", ".join(f"{k}={v}" for k, v in report.evidence_by_kind.items())
        lines.append(f"Artifacts: {kinds_str}")

    if report.executive_summary is not None:
        es = report.executive_summary
        lines.append(
            f"Readiness: {es.readiness_status.upper()} | "
            f"executed_pass_rate={round(es.executed_pass_rate * 100.0, 1)}% "
            f"({es.executed_events} executed, {es.skipped_events} skipped) | "
            f"p95={es.p95_duration_ms}ms"
        )
        lines.append(f"Headline:  {es.headline}")

    if report.evidence_completeness is not None:
        ec = report.evidence_completeness
        lines.append(
            f"Coverage:  status={ec.status} overall={ec.overall_coverage_pct}% "
            f"failures={ec.failure_coverage_pct}% "
            f"(missing={ec.failed_events_missing_evidence})"
        )
        for missing in ec.missing_evidence_tests:
            lines.append(f"  missing evidence: {missing}")

    if report.regression_summary is not None:
        rs = report.regression_summary
        lines.append(f"Regression:{' '}{rs.summary_text}")

    if report.quality_readiness is not None and report.quality_readiness.gates:
        lines.append("")
        lines.append("Quality Readiness Gates:")
        for gate in report.quality_readiness.gates:
            lines.append(
                f"  - [{gate.status.upper():<12}] {gate.name}: "
                f"actual={gate.actual} | threshold={gate.threshold}"
            )
            lines.append(f"      {gate.explanation}")

    if report.layers:
        lines.append("")
        lines.append("Layers:")
        for layer in report.layers:
            lines.append(
                f"  - {layer.layer.value:<13} total={layer.total} passed={layer.passed} "
                f"failed={layer.failed} skipped={layer.skipped} error={layer.error} "
                f"duration={layer.duration_ms}ms"
            )

    if report.failure_clusters:
        lines.append("")
        lines.append("Failure Clusters:")
        for cluster in report.failure_clusters:
            new_tag = ""
            if cluster.is_new is True:
                new_tag = ", NEW"
            elif cluster.is_new is False:
                new_tag = ", PERSISTING"
            lines.append(
                f"  - [{cluster.fingerprint}] ({cluster.severity.upper()}{new_tag}) "
                f"{cluster.error_type}: {cluster.message} "
                f"(count={cluster.count}, engines={','.join(cluster.engines)})"
            )
            for test_case in cluster.test_cases:
                lines.append(f"      case: {test_case}")
            for path in cluster.evidence_paths:
                lines.append(f"      evidence: {path}")

    if report.spans:
        lines.append("")
        lines.append("Execution & Trace Spans:")
        for span in report.spans:
            parent = span.parent_span_id or "-"
            lines.append(
                f"  * [{span.status.value:<7}] {span.layer.value}/{span.engine_name} "
                f"{span.suite_name}::{span.test_case} ({span.duration_ms}ms)"
            )
            lines.append(
                f"      traceparent={span.traceparent} parent={parent} "
                f"evidence={len(span.evidence)}"
            )
            for ref in span.evidence:
                lines.append(f"      - {ref.kind.value}: {ref.path}")

    return "\n".join(lines)


def _markdown_plain_text(value: object) -> str:
    """Collapse and escape untrusted text before embedding it in a Markdown summary."""
    normalized = " ".join(str(value).replace("\r", " ").replace("\n", " ").split())
    escapable = frozenset("\\`*_{}[]()#+-.!|>")
    return "".join(
        f"\\{char}" if char in escapable else "&lt;" if char == "<" else char for char in normalized
    )


def _format_notification_delivery_lines(run: RunRecord) -> list[str]:
    """Render persisted notifier outcomes as safe Markdown lines."""
    raw_deliveries = run.metadata.get("notification_deliveries")
    if not isinstance(raw_deliveries, list) or not raw_deliveries:
        return []
    lines = ["", "## Notification delivery", ""]
    for raw_delivery in cast(list[Any], raw_deliveries):
        if not isinstance(raw_delivery, dict):
            continue
        delivery = cast(dict[str, Any], raw_delivery)
        notifier = _markdown_plain_text(cast(object, delivery.get("notifier", "unknown")))
        status_text = str(delivery.get("status", "unknown")).replace("_", " ")
        status = _markdown_plain_text(status_text)
        line = f"- **{notifier}:** `{status}`"
        error: object = delivery.get("error")
        if isinstance(error, str) and error.strip():
            line += f" — {_markdown_plain_text(error)[:240]}"
        lines.append(line)
    return lines


def format_team_summary_markdown(report: RunReport) -> str:
    """Render a concise, shareable release summary with links to detailed evidence."""
    run = report.run
    decision = (
        report.decision_support.release_decision if report.decision_support is not None else None
    )
    decision_code = decision.decision if decision is not None else run.status.value.upper()
    decision_summary = (
        decision.summary
        if decision is not None
        else (report.executive_summary.headline if report.executive_summary is not None else "")
    )
    lines = [
        "# QAMesh Team Summary",
        "",
        f"**Release decision: `{decision_code}`**",
        _markdown_plain_text(decision_summary),
        "",
        f"- **Project:** {_markdown_plain_text(run.project_name)}",
        f"- **Environment:** {_markdown_plain_text(run.environment)}",
        f"- **Run:** {_markdown_plain_text(run.run_id)}",
        f"- **Run result:** `{run.status.value.upper()}`",
        f"- **Engines:** {_markdown_plain_text(', '.join(run.engines) or 'none')}",
        (
            f"- **Counts:** {run.passed_events} passed, {run.failed_events} failed, "
            f"{run.error_events} errors, {run.skipped_events} skipped"
        ),
    ]

    if report.executive_summary is not None:
        summary = report.executive_summary
        lines.extend(
            [
                (
                    f"- **Executed pass rate:** {round(summary.executed_pass_rate * 100.0, 1)}% "
                    f"({summary.executed_events} executed; skipped tests excluded)"
                ),
                f"- **P95 duration:** {summary.p95_duration_ms} ms",
            ]
        )

    if report.evidence_completeness is not None:
        evidence = report.evidence_completeness
        lines.append(
            f"- **Failure evidence:** {evidence.failure_coverage_pct}% "
            f"({evidence.failed_events_with_evidence}/{evidence.failed_events} failures covered)"
        )

    if report.regression_summary is not None:
        regression = report.regression_summary
        lines.extend(
            [
                "",
                f"## Change vs. baseline `{_markdown_plain_text(regression.baseline_run_id)}`",
                "",
                (
                    f"{len(regression.new_regressions)} new regression(s), "
                    f"{len(regression.fixes_verified)} verified fix(es), and "
                    f"{len(regression.persisting_failures)} persisting failure(s)."
                ),
            ]
        )

    if report.failure_clusters:
        lines.extend(["", "## Top issues", ""])
        for cluster in report.failure_clusters[:3]:
            lines.append(
                f"- **{cluster.severity.upper()} · {cluster.count} occurrence(s):** "
                f"{_markdown_plain_text(cluster.message)[:240]}"
            )

    if report.quality_intelligence is not None and report.quality_intelligence.recommendations:
        lines.extend(["", "## Suggested next actions", ""])
        for recommendation in report.quality_intelligence.recommendations[:3]:
            lines.append(
                f"- **{_markdown_plain_text(recommendation.priority.upper())}:** "
                f"{_markdown_plain_text(recommendation.title)} — "
                f"{_markdown_plain_text(recommendation.action)}"
            )

    lines.extend(_format_notification_delivery_lines(run))

    lines.extend(
        [
            "",
            "## Detailed report",
            "",
            "- [Interactive dashboard](index.html)",
            "- [Standalone HTML report](report.html)",
            "- [Machine-readable overview](data/manifest.json)",
            "",
            "Review screenshots and traces for personal or sensitive data before sharing.",
        ]
    )
    return "\n".join(lines) + "\n"


def format_run_report_markdown(report: RunReport) -> str:
    """Render a deterministic Markdown report suitable for CI summaries or docs."""
    run = report.run
    lines: list[str] = [
        f"# QAMesh Run Report: `{run.run_id}`",
        "",
        f"- **Status:** `{run.status.value.upper()}`",
        f"- **Project:** `{run.project_name}` (`{run.environment}`)",
        f"- **W3C Trace ID:** `{run.trace_id}`",
        f"- **Engines:** {', '.join(f'`{e}`' for e in run.engines) or 'none'}",
        f"- **Duration:** {run.duration_ms if run.duration_ms is not None else 0.0} ms",
        (
            f"- **Counts:** total={run.total_events}, passed={run.passed_events}, "
            f"failed={run.failed_events}, skipped={run.skipped_events}, error={run.error_events}"
        ),
    ]

    if report.executive_summary is not None:
        es = report.executive_summary
        lines.extend(
            [
                "",
                "## Executive Summary",
                "",
                f"- **Readiness:** `{es.readiness_status.upper()}` — {es.headline}",
                (
                    f"- **Executed Pass Rate:** {round(es.executed_pass_rate * 100.0, 1)}% "
                    f"({es.executed_events} executed, {es.skipped_events} skipped excluded)"
                ),
                f"- **P95 Latency:** {es.p95_duration_ms} ms",
            ]
        )
        if es.top_blocker:
            lines.append(f"- **Top Blocker:** {es.top_blocker}")

    if report.quality_readiness is not None and report.quality_readiness.gates:
        lines.extend(
            [
                "",
                "## Quality Readiness Gates",
                "",
                "| Gate | Status | Actual | Threshold | Explanation |",
                "| :--- | :--- | :--- | :--- | :--- |",
            ]
        )
        for gate in report.quality_readiness.gates:
            lines.append(
                f"| {gate.name} | `{gate.status.upper()}` | {gate.actual} | "
                f"{gate.threshold} | {gate.explanation} |"
            )

    if report.evidence_completeness is not None:
        ec = report.evidence_completeness
        lines.extend(
            [
                "",
                "## Evidence Completeness",
                "",
                (
                    f"- **Status:** `{ec.status.upper()}` | "
                    f"Overall coverage: **{ec.overall_coverage_pct}%** "
                    f"({ec.events_with_evidence}/{ec.total_events}) | "
                    f"Failure coverage: **{ec.failure_coverage_pct}%** "
                    f"({ec.failed_events_with_evidence}/{ec.failed_events})"
                ),
            ]
        )
        if ec.missing_evidence_tests:
            lines.append("- **Failing tests missing evidence:**")
            for tc in ec.missing_evidence_tests:
                lines.append(f"  - `{tc}`")

    if report.regression_summary is not None:
        rs = report.regression_summary
        lines.extend(
            [
                "",
                f"## Regression Summary (vs `{rs.baseline_run_id}`)",
                "",
                f"- {rs.summary_text}",
                f"- Executed pass rate delta: `{round(rs.pass_rate_delta * 100.0, 1):+.1f}%`",
                f"- Duration delta: `{rs.duration_delta_ms:+.1f} ms`",
            ]
        )

    if report.quality_intelligence is not None:
        qi = report.quality_intelligence
        lines.extend(
            [
                "",
                "## Quality Intelligence",
                "",
                (
                    f"- **Reliability Index:** **{qi.overall_reliability_index}/100** "
                    f"(`{qi.reliability_tier}`)"
                ),
                (
                    f"- **First-Pass Yield:** {qi.retry_analytics.first_pass_yield_pct}% "
                    f"| **Eventual Pass Rate:** {qi.retry_analytics.eventual_pass_rate_pct}% "
                    f"(passed on retry: {qi.retry_analytics.passed_on_retry})"
                ),
            ]
        )
        if qi.root_causes:
            lines.extend(["", "### Root-Cause Correlation", ""])
            for rc in qi.root_causes[:5]:
                lines.append(
                    f"- **`{rc.root_cause_key}`** (`{rc.confidence}`, origin: "
                    f"`{rc.probable_origin_layer.value}`): {rc.explanation}"
                )
        if qi.recommendations:
            lines.extend(["", "### Recommended Actions", ""])
            for rec in qi.recommendations:
                lines.append(f"- **[`{rec.priority.upper()}`]** {rec.title} — {rec.action}")

    if report.domain_intelligence is not None:
        di = report.domain_intelligence
        if any((di.api, di.performance, di.accessibility, di.device_compatibility, di.ai_eval)):
            lines.extend(["", "## Domain Intelligence", ""])
        if di.api is not None:
            lines.append(
                f"- **API:** {di.api.total_calls} calls | err={di.api.error_rate_pct}% | "
                f"avg={di.api.avg_latency_ms}ms | p95={di.api.p95_latency_ms}ms"
            )
        if di.performance is not None:
            p = di.performance
            lines.append(
                f"- **Performance:** p95={p.p95_ms}ms | rps={p.rps} | "
                f"SLA={p.sla_passed}p/{p.sla_failed}f | regression={p.regression_detected}"
            )
        if di.accessibility is not None:
            a = di.accessibility
            lines.append(
                f"- **Accessibility:** {a.total_violations} violation(s) "
                f"({a.critical_count} critical, {a.serious_count} serious) | "
                f"trend=`{a.trend_direction}`"
            )
        if di.device_compatibility is not None:
            dc = di.device_compatibility
            lines.append(f"- **Device Compatibility:** {dc.disparity_note}")
        if di.ai_eval is not None:
            ae = di.ai_eval
            lines.append(
                f"- **AI Evals:** score={ae.avg_score} | cost=`${ae.total_cost_usd}` | "
                f"tokens={ae.total_tokens} | trend=`{ae.quality_trend}`"
            )

    if report.decision_support is not None:
        ds = report.decision_support
        lines.extend(
            [
                "",
                "## Release Decision & Coverage",
                "",
                f"- **Release Decision:** `{ds.release_decision.decision}` — "
                f"{ds.release_decision.summary}",
                f"- **Project Health:** {ds.project_health.score}/100 "
                f"(`{ds.project_health.status}`) — {ds.project_health.explanation}",
            ]
        )
        rt = ds.requirements_traceability
        if rt.total_requirements > 0:
            lines.append(
                f"- **Requirements Traceability:** {rt.coverage_pct}% covered "
                f"({rt.verified_count} verified, {rt.failing_count} failing, "
                f"{rt.uncovered_count} uncovered)"
            )
        if ds.coverage_gaps.total_gaps > 0:
            lines.append(f"- **Coverage Gaps:** {ds.coverage_gaps.total_gaps} gap(s) detected")
        if ds.investigation_brief.citations:
            lines.extend(
                [
                    "",
                    "### Evidence-Cited Investigation Brief",
                    "",
                    ds.investigation_brief.summary,
                ]
            )

    lines.extend(
        [
            "",
            "## Layer Breakdown",
            "",
            "| Layer | Total | Passed | Failed | Skipped | Error | Duration (ms) |",
            "| :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for layer in report.layers:
        lines.append(
            f"| `{layer.layer.value}` | {layer.total} | {layer.passed} | {layer.failed} | "
            f"{layer.skipped} | {layer.error} | {layer.duration_ms} |"
        )

    if report.failure_clusters:
        lines.extend(["", "## Failure Clusters", ""])
        for cluster in report.failure_clusters:
            tags = [cluster.severity.upper()]
            if cluster.is_new is True:
                tags.append("NEW")
            elif cluster.is_new is False:
                tags.append("PERSISTING")
            lines.append(
                f"- **`{cluster.fingerprint}`** (`{' · '.join(tags)}`, "
                f"{cluster.error_type}, {cluster.count}x): {cluster.message}"
            )
            if cluster.evidence_paths:
                for path in cluster.evidence_paths:
                    lines.append(f"  - Evidence: `{path}`")

    lines.extend(
        [
            "",
            "## Events & W3C Trace Correlation",
            "",
            "| Status | Layer | Engine | Test Case | Duration (ms) | `traceparent` | Evidence |",
            "| :--- | :--- | :--- | :--- | ---: | :--- | ---: |",
        ]
    )
    for span in report.spans:
        lines.append(
            f"| `{span.status.value}` | `{span.layer.value}` | `{span.engine_name}` | "
            f"`{span.suite_name}::{span.test_case}` | {span.duration_ms} | "
            f"`{span.traceparent}` | {len(span.evidence)} |"
        )

    lines.extend(_format_notification_delivery_lines(run))

    return "\n".join(lines)


def format_trace_report_text(report: TraceReport) -> str:
    """Render a deterministic plain-text cross-layer trace correlation report."""
    lines: list[str] = [
        f"QAMesh Trace Correlation: {report.trace_id}",
        f"Runs:      {', '.join(r.run_id for r in report.runs) or '(none)'}",
        f"Events:    {report.total_events}",
        f"Evidence:  {report.evidence_count}",
    ]
    if report.layers:
        lines.append("")
        lines.append("Layers:")
        for layer in report.layers:
            lines.append(
                f"  - {layer.layer.value:<13} total={layer.total} passed={layer.passed} "
                f"failed={layer.failed} error={layer.error} duration={layer.duration_ms}ms"
            )
    if report.spans:
        lines.append("")
        lines.append("Correlated Spans (chronological):")
        for span in report.spans:
            parent = span.parent_span_id or "-"
            lines.append(
                f"  * [{span.status.value:<7}] run={span.run_id} "
                f"{span.layer.value}/{span.engine_name} "
                f"{span.suite_name}::{span.test_case} span={span.span_id} parent={parent}"
            )
            lines.append(f"      traceparent={span.traceparent}")
            if span.correlated_traceparents:
                lines.append(
                    f"      backend_traceparents={', '.join(span.correlated_traceparents)}"
                )
    return "\n".join(lines)


class EvidenceExcerpt(StrictSchemaModel):
    """Metadata and secret-redacted excerpt for a stored EvidenceRef."""

    evidence_id: str
    kind: EvidenceKind
    path: str
    media_type: str
    exists: bool
    size_bytes: int | None = None
    sha256: str | None = None
    integrity_verified: bool | None = None
    excerpt: str | None = None


class FailureInspection(StrictSchemaModel):
    """Confirmed execution evidence for a failed/errored event."""

    run_id: str
    trace_id: str
    event: EventSchemaV1
    confirmed_facts: dict[str, Any] = Field(default_factory=dict[str, Any])
    evidence_excerpts: list[EvidenceExcerpt] = Field(default_factory=list[EvidenceExcerpt])
    related_events_in_trace: list[TraceSpanSummary] = Field(default_factory=list[TraceSpanSummary])


class CorrelatedEvidence(StrictSchemaModel):
    """Cross-layer evidence and W3C traceparent correlation bundle."""

    trace_id: str
    run_ids: list[str] = Field(default_factory=list[str])
    layers_present: list[LayerType] = Field(default_factory=list[LayerType])
    spans: list[TraceSpanSummary] = Field(default_factory=list[TraceSpanSummary])
    traceparent_links: list[dict[str, Any]] = Field(default_factory=list[dict[str, Any]])
    evidence_items: list[EvidenceExcerpt] = Field(default_factory=list[EvidenceExcerpt])
    failure_clusters: list[FailureCluster] = Field(default_factory=list[FailureCluster])


class RunTrendPoint(StrictSchemaModel):
    """Per-run quality point in a chronological trend series."""

    run_id: str
    status: RunStatus
    started_at: str
    duration_ms: float
    total_events: int
    passed_events: int
    failed_events: int
    error_events: int
    skipped_events: int = 0
    warn_events: int = 0
    executed_events: int = 0
    pass_rate: float
    executed_pass_rate: float = 0.0


class QualityTrends(StrictSchemaModel):
    """Deterministic historical pass/flake/failure trends across stored runs."""

    window_size: int = Field(ge=1)
    total_runs: int = Field(ge=0)
    executed_events: int = Field(default=0, ge=0)
    skipped_events: int = Field(default=0, ge=0)
    overall_pass_rate: float = Field(ge=0.0, le=1.0)
    executed_pass_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    average_duration_ms: float = Field(ge=0.0)
    history_confidence: HistoryConfidence = "insufficient"
    history_note: str = ""
    runs_with_failures: int = Field(default=0, ge=0)
    excluded_incomplete_runs: int = Field(default=0, ge=0)
    recent_runs: list[RunTrendPoint] = Field(default_factory=list[RunTrendPoint])
    layer_pass_rates: dict[str, float] = Field(default_factory=dict[str, float])
    layer_executed_pass_rates: dict[str, float] = Field(default_factory=dict[str, float])
    top_failure_fingerprints: list[dict[str, Any]] = Field(default_factory=list[dict[str, Any]])


def _is_within_allowed_paths(
    candidate: Path,
    allowed_dirs: tuple[Path, ...] | None,
) -> bool:
    if allowed_dirs is None:
        return True
    if not allowed_dirs:
        return False
    try:
        resolved = candidate.resolve()
        resolved_bases = tuple(base.resolve() for base in allowed_dirs)
    except OSError:
        return False
    return any(resolved == base or base in resolved.parents for base in resolved_bases)


def read_evidence_excerpt(
    ref: EvidenceRef,
    max_bytes: int = 16384,
    *,
    root_dir: Path | None = None,
    allowed_dirs: tuple[Path, ...] | None = None,
) -> EvidenceExcerpt:
    raw_path = Path(ref.path)
    base_path = (
        (root_dir / raw_path) if (root_dir is not None and not raw_path.is_absolute()) else raw_path
    )
    resolved_direct = False
    try:
        resolved_direct = base_path.is_file()
    except OSError:
        resolved_direct = False

    if resolved_direct and not _is_within_allowed_paths(base_path, allowed_dirs):
        return EvidenceExcerpt(
            evidence_id=ref.evidence_id,
            kind=ref.kind,
            path=redact_path(ref.path),
            media_type=ref.media_type,
            exists=False,
            size_bytes=None,
            sha256=ref.sha256,
            integrity_verified=None,
            excerpt="[EVIDENCE PATH OUTSIDE ALLOWED WORKSPACE]",
        )

    path = resolve_evidence_file(ref, root_dir=root_dir, allowed_dirs=allowed_dirs)
    if path is None:
        anchor = base_path.parent
        while anchor != anchor.parent:
            try:
                if anchor.exists():
                    break
            except OSError:
                pass
            anchor = anchor.parent
        outside = allowed_dirs is not None and not _is_within_allowed_paths(anchor, allowed_dirs)
        return EvidenceExcerpt(
            evidence_id=ref.evidence_id,
            kind=ref.kind,
            path=redact_path(ref.path),
            media_type=ref.media_type,
            exists=False,
            size_bytes=None,
            sha256=ref.sha256,
            integrity_verified=None,
            excerpt="[EVIDENCE PATH OUTSIDE ALLOWED WORKSPACE]" if outside else None,
        )

    exists = path.is_file()
    size_bytes = path.stat().st_size if exists else None
    integrity_verified: bool | None = None
    excerpt: str | None = None

    if exists and ref.sha256 is not None:
        try:
            integrity_verified = compute_file_sha256(path) == ref.sha256
        except OSError:
            integrity_verified = False

    if exists and integrity_verified is False:
        excerpt = f"[EVIDENCE INTEGRITY MISMATCH: expected sha256={ref.sha256}]"
    elif exists and max_bytes > 0:
        lower_ct = ref.media_type.lower()
        lower_suffix = path.suffix.lower()
        is_json = "json" in lower_ct or lower_suffix == ".json"
        is_text = lower_ct.startswith("text/") or lower_suffix in {".log", ".txt", ".md", ".yaml"}
        try:
            if is_json:
                raw_text = path.read_text(encoding="utf-8", errors="replace")
                parsed = json.loads(raw_text)
                redacted = redact_secrets(parsed)
                serialized = json.dumps(redacted, indent=2, default=str)
                excerpt = serialized[:max_bytes]
            elif is_text:
                raw_text = path.read_text(encoding="utf-8", errors="replace")
                excerpt = redact_text(raw_text)[:max_bytes]
        except Exception:
            excerpt = None

    return EvidenceExcerpt(
        evidence_id=ref.evidence_id,
        kind=ref.kind,
        path=redact_path(ref.path),
        media_type=ref.media_type,
        exists=exists,
        size_bytes=size_bytes,
        sha256=ref.sha256,
        integrity_verified=integrity_verified,
        excerpt=excerpt,
    )


_read_evidence_excerpt = read_evidence_excerpt


def inspect_failure_event(
    store: RunStore,
    *,
    run_id: str | None = None,
    event_id: str | None = None,
    fingerprint: str | None = None,
    max_excerpt_bytes: int = 16384,
    root_dir: Path | None = None,
    allowed_dirs: tuple[Path, ...] | None = None,
) -> FailureInspection:
    """Locate a persisted failure/error event and return confirmed evidence facts."""
    store.initialize()
    target_run: RunRecord | None = None
    if run_id is not None:
        target_run = store.get_run(run_id)
        if target_run is None:
            raise ValueError(f"Run '{run_id}' not found")
        candidates: list[EventSchemaV1] = store.list_events(run_id)
    else:
        recent = store.list_runs(limit=20)
        candidates = []
        for run in recent:
            candidates.extend(store.list_events(run.run_id))

    if event_id is not None:
        matched = [ev for ev in candidates if ev.event_id == event_id]
    elif fingerprint is not None:
        matched = [ev for ev in candidates if ev.error_fingerprint == fingerprint]
    else:
        matched = [ev for ev in candidates if ev.status in (EventStatus.FAILED, EventStatus.ERROR)]

    if not matched:
        raise ValueError("No matching failed or errored event found in RunStore")

    target = matched[0]
    safe_target = redact_event(target, sanitize_paths=True)
    related_raw = store.list_events_by_trace(safe_target.trace_id)
    related_spans = [
        span
        for span in _build_span_summaries(
            [redact_event(ev, sanitize_paths=True) for ev in related_raw]
        )
        if span.event_id != safe_target.event_id
    ]
    excerpts = [
        _read_evidence_excerpt(
            ref,
            max_bytes=max_excerpt_bytes,
            root_dir=root_dir,
            allowed_dirs=allowed_dirs,
        )
        for ref in target.evidence
    ]

    confirmed_facts: dict[str, Any] = {
        "status": safe_target.status.value,
        "layer": safe_target.layer.value,
        "engine_name": safe_target.engine_name,
        "suite_name": safe_target.suite_name,
        "test_case": safe_target.test_case,
        "duration_ms": safe_target.duration_ms,
        "traceparent": _resolve_traceparent(safe_target),
        "correlated_traceparents": _extract_correlated_traceparents(safe_target),
        "error_type": safe_target.error.error_type if safe_target.error else None,
        "error_message": safe_target.error.message if safe_target.error else None,
        "stack_trace": safe_target.error.stack_trace if safe_target.error else None,
        "error_fingerprint": safe_target.error_fingerprint,
        "metrics": dict(safe_target.metrics),
        "evidence_paths": [ref.path for ref in safe_target.evidence],
    }

    return FailureInspection(
        run_id=safe_target.run_id,
        trace_id=safe_target.trace_id,
        event=safe_target,
        confirmed_facts=confirmed_facts,
        evidence_excerpts=excerpts,
        related_events_in_trace=related_spans,
    )


def correlate_trace_evidence(
    store: RunStore,
    *,
    run_id: str | None = None,
    trace_id: str | None = None,
    max_excerpt_bytes: int = 8192,
    root_dir: Path | None = None,
    allowed_dirs: tuple[Path, ...] | None = None,
) -> CorrelatedEvidence:
    """Correlate events, W3C traceparents, and artifacts across layers."""
    store.initialize()
    resolved_trace_id = trace_id
    if resolved_trace_id is None:
        if run_id is not None:
            run = store.get_run(run_id)
            if run is None:
                raise ValueError(f"Run '{run_id}' not found")
            resolved_trace_id = run.trace_id
        else:
            recent = store.list_runs(limit=1)
            if not recent:
                raise ValueError("No runs stored in RunStore")
            resolved_trace_id = recent[0].trace_id

    runs = store.list_runs_by_trace(resolved_trace_id)
    events = store.list_events_by_trace(resolved_trace_id)
    if not runs and not events:
        raise ValueError(f"No runs or events found for trace_id '{resolved_trace_id}'")

    safe_events = [redact_event(ev, sanitize_paths=True) for ev in events]
    spans = _build_span_summaries(safe_events)
    layers_present = sorted({ev.layer for ev in safe_events}, key=lambda item: item.value)
    links: list[dict[str, Any]] = []
    evidence_items: list[EvidenceExcerpt] = []

    for raw_ev, ev in zip(events, safe_events, strict=True):
        tp = _resolve_traceparent(ev)
        backend_tps = _extract_correlated_traceparents(ev)
        links.append(
            {
                "event_id": ev.event_id,
                "run_id": ev.run_id,
                "layer": ev.layer.value,
                "engine": ev.engine_name,
                "test_case": ev.test_case,
                "status": ev.status.value,
                "span_id": ev.span_id,
                "parent_span_id": ev.parent_span_id,
                "traceparent": tp,
                "correlated_traceparents": backend_tps,
            }
        )
        for ref in raw_ev.evidence:
            evidence_items.append(
                _read_evidence_excerpt(
                    ref,
                    max_bytes=max_excerpt_bytes,
                    root_dir=root_dir,
                    allowed_dirs=allowed_dirs,
                )
            )

    return CorrelatedEvidence(
        trace_id=resolved_trace_id,
        run_ids=[r.run_id for r in runs],
        layers_present=layers_present,
        spans=spans,
        traceparent_links=links,
        evidence_items=evidence_items,
        failure_clusters=_build_failure_clusters(safe_events),
    )


def compute_quality_trends(store: RunStore, *, limit: int = 20) -> QualityTrends:
    """Compute historical pass rates, durations, and top failures from RunStore."""
    store.initialize()
    runs = store.list_runs(limit=limit)
    if not runs:
        conf, note = _classify_history_confidence(0)
        return QualityTrends(
            window_size=limit,
            total_runs=0,
            overall_pass_rate=0.0,
            executed_pass_rate=0.0,
            average_duration_ms=0.0,
            history_confidence=conf,
            history_note=note,
        )

    ordered_runs = list(reversed(runs))
    completed_statuses = {RunStatus.PASSED, RunStatus.FAILED, RunStatus.ERROR}
    completed_runs = [r for r in ordered_runs if r.status in completed_statuses]
    excluded_incomplete = len(ordered_runs) - len(completed_runs)
    all_events: list[EventSchemaV1] = []
    points: list[RunTrendPoint] = []
    runs_with_failures = 0
    for run in ordered_runs:
        evs = store.list_events(run.run_id)
        if run.status in completed_statuses:
            all_events.extend(evs)
            if run.failed_events > 0 or run.error_events > 0:
                runs_with_failures += 1
        warn_cnt = sum(1 for ev in evs if ev.status == EventStatus.WARN)
        executed = max(0, run.total_events - run.skipped_events)
        rate = round(run.passed_events / run.total_events, 4) if run.total_events > 0 else 0.0
        exec_rate = _compute_executed_rate(run.passed_events, executed)
        points.append(
            RunTrendPoint(
                run_id=run.run_id,
                status=run.status,
                started_at=run.started_at.isoformat(),
                duration_ms=run.duration_ms if run.duration_ms is not None else 0.0,
                total_events=run.total_events,
                passed_events=run.passed_events,
                failed_events=run.failed_events,
                error_events=run.error_events,
                skipped_events=run.skipped_events,
                warn_events=warn_cnt,
                executed_events=executed,
                pass_rate=rate,
                executed_pass_rate=exec_rate,
            )
        )

    baseline_runs = completed_runs if completed_runs else ordered_runs
    total_events = sum(r.total_events for r in baseline_runs)
    total_skipped = sum(r.skipped_events for r in baseline_runs)
    total_executed = max(0, total_events - total_skipped)
    total_passed = sum(r.passed_events for r in baseline_runs)
    overall_pass_rate = round(total_passed / total_events, 4) if total_events > 0 else 0.0
    executed_pass_rate = _compute_executed_rate(total_passed, total_executed)
    durations = [r.duration_ms for r in baseline_runs if r.duration_ms is not None]
    avg_duration = round(sum(durations) / len(durations), 3) if durations else 0.0
    conf, note = _classify_history_confidence(len(completed_runs))
    if excluded_incomplete > 0:
        note = f"{note} Excluded {excluded_incomplete} incomplete/interrupted run(s) from baseline."

    layer_stats: dict[str, list[EventSchemaV1]] = defaultdict(list)
    for ev in all_events:
        layer_stats[ev.layer.value].append(ev)
    layer_pass_rates: dict[str, float] = {}
    layer_executed_pass_rates: dict[str, float] = {}
    for layer_name in sorted(layer_stats):
        evs = layer_stats[layer_name]
        passed_cnt = sum(1 for ev in evs if ev.status == EventStatus.PASSED)
        executed_cnt = sum(1 for ev in evs if ev.status != EventStatus.SKIPPED)
        layer_pass_rates[layer_name] = round(passed_cnt / len(evs), 4) if evs else 0.0
        layer_executed_pass_rates[layer_name] = _compute_executed_rate(passed_cnt, executed_cnt)

    clusters = _build_failure_clusters(all_events)
    top_failures = [
        {
            "fingerprint": c.fingerprint,
            "error_type": c.error_type,
            "message": c.message,
            "count": c.count,
            "severity": c.severity,
            "engines": c.engines,
            "test_cases": c.test_cases,
        }
        for c in clusters[:10]
    ]

    return QualityTrends(
        window_size=limit,
        total_runs=len(ordered_runs),
        executed_events=total_executed,
        skipped_events=total_skipped,
        overall_pass_rate=overall_pass_rate,
        executed_pass_rate=executed_pass_rate,
        average_duration_ms=avg_duration,
        history_confidence=conf,
        history_note=note,
        runs_with_failures=runs_with_failures,
        excluded_incomplete_runs=excluded_incomplete,
        recent_runs=points,
        layer_pass_rates=layer_pass_rates,
        layer_executed_pass_rates=layer_executed_pass_rates,
        top_failure_fingerprints=top_failures,
    )
