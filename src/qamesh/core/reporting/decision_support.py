"""Phase 4 Quality Coverage & Decision Support analytics."""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, Literal, cast

from pydantic import Field, model_validator

from qamesh.core.events.schema_v1 import (
    EventSchemaV1,
    EventStatus,
    LayerType,
    StrictSchemaModel,
)
from qamesh.core.reporting.domain_intelligence import DomainIntelligenceReport
from qamesh.core.reporting.intelligence import QualityIntelligenceReport
from qamesh.core.reporting.requirements_inventory import RequirementInventory

RequirementStatus = Literal["verified", "warning", "failing", "skipped", "uncovered"]
ReleaseDecisionCode = Literal["GO", "GO_WITH_CONDITIONS", "NO_GO", "INCONCLUSIVE"]
HealthStatus = Literal["healthy", "watch", "at_risk", "insufficient_data"]
PolicyGateStatus = Literal["pass", "warn", "fail", "inconclusive"]

_REQ_PREFIXES = ("req:", "requirement:", "jira:", "story:", "spec:")


class RequirementTraceEntry(StrictSchemaModel):
    """Traceability mapping from a requirement ID to linked test executions."""

    requirement_id: str
    status: RequirementStatus
    test_cases: list[str] = Field(default_factory=list[str])
    passed_count: int = Field(default=0, ge=0)
    failed_count: int = Field(default=0, ge=0)
    skipped_count: int = Field(default=0, ge=0)
    title: str = ""
    external_status: str = ""
    project: str = ""


class RequirementsTraceability(StrictSchemaModel):
    """Aggregated requirements-to-tests traceability matrix.

    Separates linked coverage (any associated test, including skipped) from verified
    coverage (executed with >= 1 passing test and 0 failing/errored tests).
    """

    total_requirements: int = Field(ge=0)
    linked_count: int = Field(default=0, ge=0)
    executed_count: int = Field(default=0, ge=0)
    verified_count: int = Field(ge=0)
    warning_count: int = Field(default=0, ge=0)
    failing_count: int = Field(ge=0)
    skipped_only_count: int = Field(default=0, ge=0)
    uncovered_count: int = Field(ge=0)
    linked_coverage_pct: float = Field(default=0.0, ge=0.0, le=100.0)
    verified_coverage_pct: float = Field(default=0.0, ge=0.0, le=100.0)
    coverage_pct: float = Field(ge=0.0, le=100.0)
    coverage_scope: Literal["linked_ids_only", "inventory"] = "linked_ids_only"
    inventory_source: str | None = None
    inventory_synced_at: datetime | None = None
    inventory_snapshot_version: str | None = None
    inventory_stale: bool | None = None
    entries: list[RequirementTraceEntry] = Field(default_factory=list[RequirementTraceEntry])


class CoverageGap(StrictSchemaModel):
    """Single actionable coverage gap identified in a run."""

    gap_type: Literal["uncovered_requirement", "missing_layer", "skipped_suite", "unlinked_tests"]
    severity: Literal["high", "medium", "low"]
    target: str
    explanation: str


class CoverageGapReport(StrictSchemaModel):
    """Summary of detected coverage gaps across requirements, layers, and suites."""

    total_gaps: int = Field(ge=0)
    gaps: list[CoverageGap] = Field(default_factory=list[CoverageGap])


class ReleaseGatePolicy(StrictSchemaModel):
    """Configurable thresholds for release go/no-go quality gates.

    ``block_on_perf_regression`` controls whether a performance regression/SLA breach blocks
    release (and emits a non-blocking inconclusive check if p95 is missing/partial while
    performance events exist). ``require_performance`` additionally makes performance
    execution and complete p95 evidence mandatory—returning ``INCONCLUSIVE`` if missing.
    """

    profile: Literal["strict", "balanced", "smoke"] = "strict"
    min_executed_pass_rate: float = Field(default=1.0, ge=0.0, le=1.0)
    max_failures: int = Field(default=0, ge=0)
    max_critical_a11y: int = Field(default=0, ge=0)
    min_failure_evidence_pct: float = Field(default=100.0, ge=0.0, le=100.0)
    max_skipped_ratio: float = Field(default=0.30, ge=0.0, le=1.0)
    block_on_perf_regression: bool = True
    require_accessibility: bool = False
    require_performance: bool = False
    require_reliability: bool = False
    min_reliability_index: float = Field(default=0.0, ge=0.0, le=100.0)
    by_layer: dict[str, ScopedGatePolicy] = Field(default_factory=dict)
    by_priority: dict[str, ScopedGatePolicy] = Field(default_factory=dict)
    by_suite: dict[str, ScopedGatePolicy] = Field(default_factory=dict)
    waivers: tuple[ReleaseGateWaiver, ...] = ()

    @model_validator(mode="before")
    @classmethod
    def _apply_named_profile_defaults(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        data = cast(dict[str, Any], value.copy())
        profile = data.get("profile", "strict")
        profile_name = profile if isinstance(profile, str) else "strict"
        profile_defaults = {
            "balanced": {
                "min_executed_pass_rate": 0.98,
                "max_failures": 3,
                "min_failure_evidence_pct": 80.0,
                "max_skipped_ratio": 0.40,
            },
            "smoke": {
                "min_executed_pass_rate": 0.90,
                "max_failures": 5,
                "min_failure_evidence_pct": 0.0,
                "max_skipped_ratio": 0.50,
            },
        }
        for name, default in profile_defaults.get(profile_name, {}).items():
            data.setdefault(name, default)
        return data

    @classmethod
    def named(cls, profile: Literal["strict", "balanced", "smoke"]) -> ReleaseGatePolicy:
        """Build one of the documented release-gate profiles."""
        return cls(profile=profile)


class ScopedGatePolicy(StrictSchemaModel):
    """Optional override values for one layer, priority, or suite scope."""

    min_executed_pass_rate: float | None = Field(default=None, ge=0.0, le=1.0)
    max_failures: int | None = Field(default=None, ge=0)


class ReleaseGateWaiver(StrictSchemaModel):
    """Auditable, expiring exception scoped to a test and/or gate."""

    waiver_id: str = Field(default_factory=lambda: uuid.uuid4().hex, min_length=1)
    reason: str = Field(min_length=1)
    issue_link: str | None = None
    owner: str = Field(min_length=1)
    approver: str = Field(min_length=1)
    created_at: datetime
    expires_at: datetime
    test_id: str | None = None
    suite: str | None = None
    layer: str | None = None
    priority: str | None = None
    gate_id: str | None = None

    @model_validator(mode="after")
    def _validate_scope_and_lifetime(self) -> ReleaseGateWaiver:
        if not any((self.test_id, self.suite, self.layer, self.priority, self.gate_id)):
            raise ValueError("A waiver must identify a test, suite, layer, priority, or gate")
        if self.created_at.tzinfo is None or self.expires_at.tzinfo is None:
            raise ValueError("Waiver timestamps must include a timezone")
        if self.expires_at <= self.created_at:
            raise ValueError("Waiver expiry must be after its creation time")
        return self


ReleaseGatePolicy.model_rebuild()


class ReleaseGateResult(StrictSchemaModel):
    """Outcome of a single configurable release gate rule."""

    gate_id: str
    name: str
    status: PolicyGateStatus
    actual: str
    target: str
    blocking: bool
    explanation: str
    waived_count: int = Field(default=0, ge=0)
    waived_test_ids: list[str] = Field(default_factory=list[str])


class ReleaseDecision(StrictSchemaModel):
    """Go / Go-With-Conditions / No-Go release decision with explicit gate proof."""

    decision: ReleaseDecisionCode
    summary: str
    blocking_failures: int = Field(ge=0)
    warnings: int = Field(ge=0)
    policy_profile: Literal["strict", "balanced", "smoke"] = "strict"
    active_waivers: int = Field(default=0, ge=0)
    expired_waivers: int = Field(default=0, ge=0)
    gates: list[ReleaseGateResult] = Field(default_factory=list[ReleaseGateResult])


class ProjectHealthScore(StrictSchemaModel):
    """Composite 0-100 project health score derived from historical run metrics."""

    score: float = Field(ge=0.0, le=100.0)
    status: HealthStatus
    runs_analyzed: int = Field(ge=0)
    pass_rate_component: float = Field(ge=0.0, le=100.0)
    stability_component: float = Field(ge=0.0, le=100.0)
    explanation: str


class InvestigationCitation(StrictSchemaModel):
    """Verifiable artifact or event citation backing an investigation claim."""

    event_id: str
    test_case: str
    layer: LayerType
    traceparent: str
    error_fingerprint: str | None = None
    evidence_ids: list[str] = Field(default_factory=list[str])
    evidence_paths: list[str] = Field(default_factory=list[str])


class InvestigationBrief(StrictSchemaModel):
    """Structured, citation-backed investigation brief for AI assistants and engineers."""

    summary: str
    findings: list[str] = Field(default_factory=list[str])
    citations: list[InvestigationCitation] = Field(default_factory=list[InvestigationCitation])
    suggested_prompt: str


class DecisionSupportReport(StrictSchemaModel):
    """Aggregated Phase 4 Quality Coverage & Decision Support report."""

    requirements_traceability: RequirementsTraceability
    coverage_gaps: CoverageGapReport
    release_decision: ReleaseDecision
    project_health: ProjectHealthScore
    investigation_brief: InvestigationBrief


def _extract_requirement_ids(ev: EventSchemaV1) -> list[str]:
    found: set[str] = set()
    for tag in ev.tags:
        lower = tag.lower()
        for prefix in _REQ_PREFIXES:
            if lower.startswith(prefix):
                req_id = tag[len(prefix) :].strip()
                if req_id:
                    found.add(req_id)
    for key in ("requirements", "requirement_ids"):
        raw = ev.metadata.get(key)
        if isinstance(raw, list):
            for item in cast(list[object], raw):
                if isinstance(item, str) and item.strip():
                    found.add(item.strip())
    return sorted(found)


def build_requirements_traceability(
    events: Sequence[EventSchemaV1],
    *,
    expected_requirements: Sequence[str] | None = None,
    inventory: RequirementInventory | None = None,
) -> RequirementsTraceability:
    """Map requirement IDs from tags/metadata to executed test cases."""
    buckets: dict[str, list[EventSchemaV1]] = defaultdict(list)
    for ev in events:
        for req_id in _extract_requirement_ids(ev):
            buckets[req_id].append(ev)

    inventory_ids: set[str] = set(inventory.requirement_ids) if inventory is not None else set()
    all_ids = sorted(set(buckets.keys()) | set(expected_requirements or ()) | inventory_ids)
    inventory_details = inventory.details if inventory is not None else {}
    entries: list[RequirementTraceEntry] = []
    linked = 0
    executed_reqs = 0
    verified = 0
    warning_reqs = 0
    failing = 0
    skipped_only = 0
    uncovered = 0

    for req_id in all_ids:
        evs = buckets.get(req_id, [])
        if not evs:
            uncovered += 1
            details = inventory_details.get(req_id, {})
            entries.append(
                RequirementTraceEntry(
                    requirement_id=req_id,
                    status="uncovered",
                    title=details.get("title", ""),
                    external_status=details.get("external_status", ""),
                    project=details.get("project", ""),
                )
            )
            continue
        linked += 1
        passed = sum(1 for e in evs if e.status == EventStatus.PASSED)
        warned = sum(1 for e in evs if e.status == EventStatus.WARN)
        failed = sum(1 for e in evs if e.status in (EventStatus.FAILED, EventStatus.ERROR))
        skipped = sum(1 for e in evs if e.status == EventStatus.SKIPPED)
        if passed + failed + warned > 0:
            executed_reqs += 1
        if failed > 0:
            status: RequirementStatus = "failing"
            failing += 1
        elif warned > 0:
            status = "warning"
            warning_reqs += 1
        elif passed > 0:
            status = "verified"
            verified += 1
        else:
            status = "skipped"
            skipped_only += 1
        details = inventory_details.get(req_id, {})
        entries.append(
            RequirementTraceEntry(
                requirement_id=req_id,
                status=status,
                test_cases=sorted({f"{e.suite_name}::{e.test_case}" for e in evs}),
                passed_count=passed,
                failed_count=failed,
                skipped_count=skipped,
                title=details.get("title", ""),
                external_status=details.get("external_status", ""),
                project=details.get("project", ""),
            )
        )

    total = len(all_ids)
    linked_pct = round((linked / total) * 100.0, 1) if total > 0 else 0.0
    verified_pct = round((verified / total) * 100.0, 1) if total > 0 else 0.0
    return RequirementsTraceability(
        total_requirements=total,
        linked_count=linked,
        executed_count=executed_reqs,
        verified_count=verified,
        warning_count=warning_reqs,
        failing_count=failing,
        skipped_only_count=skipped_only,
        uncovered_count=uncovered,
        linked_coverage_pct=linked_pct,
        verified_coverage_pct=verified_pct,
        coverage_pct=verified_pct,
        coverage_scope="inventory" if inventory is not None else "linked_ids_only",
        inventory_source=inventory.source if inventory is not None else None,
        inventory_synced_at=inventory.synced_at if inventory is not None else None,
        inventory_snapshot_version=inventory.snapshot_version if inventory is not None else None,
        inventory_stale=inventory.is_stale() if inventory is not None else None,
        entries=entries,
    )


def analyze_coverage_gaps(
    events: Sequence[EventSchemaV1],
    traceability: RequirementsTraceability,
    *,
    expected_layers: Sequence[LayerType] | None = None,
) -> CoverageGapReport:
    """Identify uncovered requirements, missing layers, skipped suites, and unlinked tests."""
    gaps: list[CoverageGap] = []

    for entry in traceability.entries:
        if entry.status == "uncovered":
            gaps.append(
                CoverageGap(
                    gap_type="uncovered_requirement",
                    severity="high",
                    target=entry.requirement_id,
                    explanation=f"Requirement '{entry.requirement_id}' has no linked tests.",
                )
            )

    present_layers = {ev.layer for ev in events}
    for layer in expected_layers or ():
        if layer not in present_layers:
            gaps.append(
                CoverageGap(
                    gap_type="missing_layer",
                    severity="high",
                    target=layer.value,
                    explanation=f"Expected testing layer '{layer.value}' did not execute.",
                )
            )

    suites: dict[str, list[EventSchemaV1]] = defaultdict(list)
    for ev in events:
        suites[f"{ev.engine_name}::{ev.suite_name}"].append(ev)
    for suite_key in sorted(suites):
        evs = suites[suite_key]
        if evs and all(ev.status == EventStatus.SKIPPED for ev in evs):
            gaps.append(
                CoverageGap(
                    gap_type="skipped_suite",
                    severity="medium",
                    target=suite_key,
                    explanation=f"All {len(evs)} test(s) in suite '{suite_key}' were skipped.",
                )
            )

    if traceability.total_requirements > 0:
        unlinked = [ev for ev in events if not _extract_requirement_ids(ev)]
        if unlinked:
            gaps.append(
                CoverageGap(
                    gap_type="unlinked_tests",
                    severity="low",
                    target=f"{len(unlinked)} test(s)",
                    explanation=(
                        f"{len(unlinked)} test(s) are not linked to any requirement ID tag."
                    ),
                )
            )

    return CoverageGapReport(total_gaps=len(gaps), gaps=gaps)


def _waiver_matches_event(
    waiver: ReleaseGateWaiver,
    event: EventSchemaV1,
    gate_id: str,
) -> bool:
    if waiver.gate_id and not (
        gate_id == waiver.gate_id or gate_id.startswith(f"{waiver.gate_id}:")
    ):
        return False
    if waiver.test_id and waiver.test_id not in {
        event.test_id,
        event.test_case,
        f"{event.engine_name}::{event.layer.value}::{event.suite_name}::{event.test_case}",
    }:
        return False
    if waiver.suite and waiver.suite != event.suite_name:
        return False
    if waiver.layer and waiver.layer != event.layer.value:
        return False
    return not (waiver.priority and waiver.priority != event.priority)


def _active_and_expired_waivers(
    policy: ReleaseGatePolicy,
    evaluated_at: datetime,
) -> tuple[tuple[ReleaseGateWaiver, ...], tuple[ReleaseGateWaiver, ...]]:
    active = tuple(
        waiver for waiver in policy.waivers if waiver.created_at <= evaluated_at < waiver.expires_at
    )
    expired = tuple(waiver for waiver in policy.waivers if waiver.expires_at <= evaluated_at)
    return active, expired


def evaluate_release_gates(
    events: Sequence[EventSchemaV1],
    *,
    policy: ReleaseGatePolicy | None = None,
    quality_intelligence: QualityIntelligenceReport | None = None,
    domain_intelligence: DomainIntelligenceReport | None = None,
    evaluated_at: datetime | None = None,
) -> ReleaseDecision:
    """Evaluate configurable go/no-go release quality gates."""
    pol = policy or ReleaseGatePolicy()
    now = evaluated_at or datetime.now(UTC)
    active_waivers, expired_waivers = _active_and_expired_waivers(pol, now)
    total = len(events)
    skipped = sum(1 for ev in events if ev.status == EventStatus.SKIPPED)
    executed = max(0, total - skipped)
    passed = sum(1 for ev in events if ev.status == EventStatus.PASSED)
    failed_evs = [ev for ev in events if ev.status in (EventStatus.FAILED, EventStatus.ERROR)]
    waived_failures = [
        ev
        for ev in failed_evs
        if any(_waiver_matches_event(waiver, ev, "max_failures") for waiver in active_waivers)
    ]
    waived_event_ids = {ev.event_id for ev in waived_failures}
    failed_cnt = len(failed_evs) - len(waived_event_ids)
    waived_rate_ids = {
        ev.event_id
        for ev in failed_evs
        if any(_waiver_matches_event(waiver, ev, "executed_pass_rate") for waiver in active_waivers)
    }
    effective_executed = max(0, executed - len(waived_rate_ids))
    exec_rate = (passed / effective_executed) if effective_executed > 0 else 0.0
    skip_ratio = (skipped / total) if total > 0 else 0.0
    ev_with_art = sum(1 for ev in failed_evs if ev.evidence)
    ev_pct = (ev_with_art / failed_cnt) * 100.0 if failed_cnt > 0 else 100.0

    gates: list[ReleaseGateResult] = [
        ReleaseGateResult(
            gate_id="max_failures",
            name="Failure Ceiling",
            status=(
                "inconclusive"
                if executed == 0
                else ("pass" if failed_cnt <= pol.max_failures else "fail")
            ),
            actual="N/A" if executed == 0 else str(failed_cnt),
            target=f"<= {pol.max_failures}",
            blocking=True,
            explanation=(
                "No executable tests ran (all skipped or empty run)."
                if executed == 0
                else (
                    "Failure count is within release policy."
                    if failed_cnt <= pol.max_failures
                    else f"{failed_cnt} failing/errored test(s) exceed policy limit."
                )
            ),
            waived_count=len(waived_event_ids),
            waived_test_ids=sorted(ev.test_id or ev.test_case for ev in waived_failures),
        ),
        ReleaseGateResult(
            gate_id="executed_pass_rate",
            name="Executed Pass Rate",
            status=(
                "inconclusive"
                if executed == 0
                else ("pass" if exec_rate >= pol.min_executed_pass_rate else "fail")
            ),
            actual="N/A" if executed == 0 else f"{round(exec_rate * 100.0, 1)}%",
            target=f">= {round(pol.min_executed_pass_rate * 100.0, 1)}%",
            blocking=True,
            explanation=(
                "No executable tests ran; pass rate cannot be evaluated."
                if executed == 0
                else (
                    "Executed pass rate meets policy threshold."
                    if exec_rate >= pol.min_executed_pass_rate
                    else "Executed pass rate (excluding skipped) is below policy threshold."
                )
            ),
            waived_count=len(waived_rate_ids),
            waived_test_ids=sorted(
                ev.test_id or ev.test_case for ev in failed_evs if ev.event_id in waived_rate_ids
            ),
        ),
        ReleaseGateResult(
            gate_id="failure_evidence",
            name="Failure Evidence Coverage",
            status="pass" if ev_pct >= pol.min_failure_evidence_pct else "warn",
            actual=f"{round(ev_pct, 1)}%",
            target=f">= {pol.min_failure_evidence_pct}%",
            blocking=False,
            explanation=(
                "Diagnostic evidence meets policy threshold."
                if ev_pct >= pol.min_failure_evidence_pct
                else "Some failing tests lack diagnostic artifacts for triage."
            ),
        ),
        ReleaseGateResult(
            gate_id="skipped_ratio",
            name="Skipped Ratio",
            status="pass" if skip_ratio <= pol.max_skipped_ratio else "warn",
            actual=f"{round(skip_ratio * 100.0, 1)}%",
            target=f"<= {round(pol.max_skipped_ratio * 100.0, 1)}%",
            blocking=False,
            explanation=(
                "Skipped ratio is acceptable."
                if skip_ratio <= pol.max_skipped_ratio
                else "High skipped ratio reduces release confidence."
            ),
        ),
    ]

    def add_scoped_checks(scope_name: str, rules: dict[str, ScopedGatePolicy]) -> None:
        for scope_value, override in sorted(rules.items()):
            if scope_name == "layer":
                scoped_events = [ev for ev in events if ev.layer.value == scope_value]
            elif scope_name == "priority":
                scoped_events = [ev for ev in events if ev.priority == scope_value]
            else:
                scoped_events = [ev for ev in events if ev.suite_name == scope_value]
            if not scoped_events:
                continue
            scope_id = f"{scope_name}:{scope_value}"
            scoped_executed = sum(1 for ev in scoped_events if ev.status != EventStatus.SKIPPED)
            scoped_failed = [
                ev for ev in scoped_events if ev.status in (EventStatus.FAILED, EventStatus.ERROR)
            ]
            for gate_name, limit, actual_value, threshold, _op in (
                (
                    "max_failures",
                    override.max_failures,
                    len(scoped_failed),
                    override.max_failures,
                    "<=",
                ),
                (
                    "executed_pass_rate",
                    override.min_executed_pass_rate,
                    sum(1 for ev in scoped_events if ev.status == EventStatus.PASSED),
                    override.min_executed_pass_rate,
                    ">=",
                ),
            ):
                if limit is None:
                    continue
                gate_id = f"{gate_name}:{scope_id}"
                scoped_waived = [
                    ev
                    for ev in scoped_failed
                    if any(_waiver_matches_event(waiver, ev, gate_id) for waiver in active_waivers)
                ]
                waived_ids = {ev.event_id for ev in scoped_waived}
                if gate_name == "max_failures":
                    actual = len(scoped_failed) - len(waived_ids)
                    target_value = cast(int, threshold)
                    passed_gate = actual <= target_value
                    actual_text = str(actual)
                    target_text = f"<= {target_value}"
                else:
                    effective_count = max(0, scoped_executed - len(waived_ids))
                    actual = actual_value / effective_count if effective_count else 0.0
                    target_value = cast(float, threshold)
                    passed_gate = actual >= target_value
                    actual_text = f"{round(actual * 100.0, 1)}%"
                    target_text = f">= {round(target_value * 100.0, 1)}%"
                gates.append(
                    ReleaseGateResult(
                        gate_id=gate_id,
                        name=f"{scope_value} {gate_name.replace('_', ' ').title()}",
                        status="pass" if passed_gate else "fail",
                        actual=actual_text,
                        target=target_text,
                        blocking=True,
                        explanation=(
                            f"Scoped {scope_name} policy passed for '{scope_value}'."
                            if passed_gate
                            else f"Scoped {scope_name} policy failed for '{scope_value}'."
                        ),
                        waived_count=len(waived_ids),
                        waived_test_ids=sorted(ev.test_id or ev.test_case for ev in scoped_waived),
                    )
                )

    add_scoped_checks("layer", pol.by_layer)
    add_scoped_checks("priority", pol.by_priority)
    add_scoped_checks("suite", pol.by_suite)

    if active_waivers:
        gates.append(
            ReleaseGateResult(
                gate_id="active_waivers",
                name="Active Known-Issue Waivers",
                status="warn",
                actual=str(len(active_waivers)),
                target="reviewed before release",
                blocking=False,
                explanation="Active waivers remain visible and do not change stored test outcomes.",
                waived_count=len(waived_event_ids),
                waived_test_ids=sorted(ev.test_id or ev.test_case for ev in waived_failures),
            )
        )
    for waiver in expired_waivers:
        gates.append(
            ReleaseGateResult(
                gate_id=f"expired_waiver:{waiver.waiver_id}",
                name="Expired Known-Issue Waiver",
                status="warn",
                actual=waiver.expires_at.isoformat(),
                target="renew explicitly or remove",
                blocking=False,
                explanation=(
                    f"Waiver for {waiver.test_id or waiver.suite or waiver.gate_id} expired; "
                    "it no longer suppresses release-gate findings."
                ),
            )
        )

    a11y_data = domain_intelligence.accessibility if domain_intelligence is not None else None
    if a11y_data is not None:
        crit = a11y_data.critical_count
        if crit > pol.max_critical_a11y:
            gates.append(
                ReleaseGateResult(
                    gate_id="a11y_critical",
                    name="Critical Accessibility Violations",
                    status="fail",
                    actual=str(crit),
                    target=f"<= {pol.max_critical_a11y}",
                    blocking=True,
                    explanation=f"{crit} critical accessibility violation(s) block release.",
                )
            )
        elif a11y_data.critical_metric_missing:
            gates.append(
                ReleaseGateResult(
                    gate_id="a11y_critical",
                    name="Critical Accessibility Violations",
                    status="inconclusive",
                    actual=(
                        f"incomplete ({a11y_data.critical_audits_reporting}/"
                        f"{a11y_data.total_audits} reporting critical count)"
                    ),
                    target=f"<= {pol.max_critical_a11y}",
                    blocking=pol.require_accessibility,
                    explanation=(
                        "Accessibility audit events lacked critical-violation measurements; "
                        "missing counts are not treated as zero."
                    ),
                )
            )
        else:
            gates.append(
                ReleaseGateResult(
                    gate_id="a11y_critical",
                    name="Critical Accessibility Violations",
                    status="pass",
                    actual=str(crit),
                    target=f"<= {pol.max_critical_a11y}",
                    blocking=True,
                    explanation="Critical WCAG violations within policy (explicitly measured).",
                )
            )
    elif pol.require_accessibility:
        gates.append(
            ReleaseGateResult(
                gate_id="a11y_critical",
                name="Critical Accessibility Violations",
                status="inconclusive",
                actual="not evaluated",
                target=f"<= {pol.max_critical_a11y}",
                blocking=True,
                explanation=(
                    "Accessibility evidence is required by policy but no accessibility "
                    "audit events were recorded."
                ),
            )
        )

    perf_data = domain_intelligence.performance if domain_intelligence is not None else None
    if perf_data is not None:
        # Minimum evidence for a valid p95 regression check is p95 reported by every profile.
        # Optional metrics (avg_ms, rps, p90_ms, error_rate) do NOT invalidate a complete p95 check.
        p95_incomplete = (
            perf_data.p95_profiles_reporting == 0
            or perf_data.p95_profiles_reporting < perf_data.profiles_count
        )
        if pol.block_on_perf_regression and perf_data.regression_detected:
            gates.append(
                ReleaseGateResult(
                    gate_id="perf_regression",
                    name="Performance Regression Check",
                    status="fail",
                    actual="regression",
                    target="no regression",
                    blocking=True,
                    explanation="Performance regression or SLA breach detected.",
                )
            )
        elif p95_incomplete and (pol.require_performance or pol.block_on_perf_regression):
            gates.append(
                ReleaseGateResult(
                    gate_id="perf_regression",
                    name="Performance Evidence & Regression",
                    status="inconclusive",
                    actual=(
                        f"incomplete ({perf_data.p95_profiles_reporting}/"
                        f"{perf_data.profiles_count} reporting p95)"
                    ),
                    target="all profiles report p95",
                    blocking=pol.require_performance,
                    explanation=(
                        "Performance regression check cannot pass because p95 latency "
                        "is missing for one or more performance profiles."
                    ),
                )
            )
        elif pol.require_performance or pol.block_on_perf_regression:
            gates.append(
                ReleaseGateResult(
                    gate_id="perf_regression",
                    name="Performance Evidence & Regression",
                    status="pass",
                    actual="clean",
                    target="no regression",
                    blocking=True,
                    explanation=(
                        "Complete p95 performance evidence present and no regression detected."
                        if pol.block_on_perf_regression
                        else "Required performance p95 evidence is present and complete."
                    ),
                )
            )
    elif pol.require_performance:
        gates.append(
            ReleaseGateResult(
                gate_id="perf_regression",
                name="Performance Evidence & Regression",
                status="inconclusive",
                actual="not evaluated",
                target="required performance evidence",
                blocking=True,
                explanation=(
                    "Performance evidence is required by policy but no performance "
                    "events were recorded."
                ),
            )
        )

    if pol.min_reliability_index > 0 or pol.require_reliability:
        if quality_intelligence is not None:
            rel = quality_intelligence.overall_reliability_index
            gates.append(
                ReleaseGateResult(
                    gate_id="reliability_index",
                    name="Reliability Index",
                    status="pass" if rel >= pol.min_reliability_index else "warn",
                    actual=str(rel),
                    target=f">= {pol.min_reliability_index}",
                    blocking=False,
                    explanation=(
                        "Suite reliability meets policy threshold."
                        if rel >= pol.min_reliability_index
                        else "Suite reliability is below target index."
                    ),
                )
            )
        else:
            gates.append(
                ReleaseGateResult(
                    gate_id="reliability_index",
                    name="Reliability Index",
                    status="inconclusive",
                    actual="not evaluated",
                    target=f">= {pol.min_reliability_index}",
                    blocking=pol.require_reliability,
                    explanation=(
                        "Reliability evidence was requested by policy but no reliability "
                        "intelligence data is available."
                    ),
                )
            )

    blocking_fails = sum(1 for g in gates if g.blocking and g.status == "fail")
    blocking_inconclusive = sum(1 for g in gates if g.blocking and g.status == "inconclusive")
    warnings = sum(1 for g in gates if g.status == "warn")
    if blocking_fails > 0:
        decision: ReleaseDecisionCode = "NO_GO"
        summary = f"NO_GO — {blocking_fails} blocking release gate(s) failed."
    elif executed == 0:
        decision = "INCONCLUSIVE"
        summary = "INCONCLUSIVE — No executable tests ran (empty or all-skipped run)."
    elif blocking_inconclusive > 0:
        decision = "INCONCLUSIVE"
        summary = (
            f"INCONCLUSIVE — {blocking_inconclusive} mandatory release gate(s) lacked evidence."
        )
    elif warnings > 0:
        decision = "GO_WITH_CONDITIONS"
        summary = f"GO_WITH_CONDITIONS — All blocking gates passed with {warnings} warning(s)."
    else:
        decision = "GO"
        summary = "GO — All release quality gates passed."

    return ReleaseDecision(
        decision=decision,
        summary=summary,
        blocking_failures=blocking_fails,
        warnings=warnings,
        policy_profile=pol.profile,
        active_waivers=len(active_waivers),
        expired_waivers=len(expired_waivers),
        gates=gates,
    )


def compute_project_health(
    *,
    runs_analyzed: int,
    executed_pass_rate: float,
    reliability_index: float,
) -> ProjectHealthScore:
    """Compute a 0-100 composite project health score with explicit confidence."""
    if runs_analyzed < 2:
        return ProjectHealthScore(
            score=round(executed_pass_rate * 100.0, 1),
            status="insufficient_data",
            runs_analyzed=runs_analyzed,
            pass_rate_component=round(executed_pass_rate * 100.0, 1),
            stability_component=round(reliability_index, 1),
            explanation="Need at least 2 runs to establish a reliable project health score.",
        )

    pass_comp = round(max(0.0, min(100.0, executed_pass_rate * 100.0)), 1)
    stab_comp = round(max(0.0, min(100.0, reliability_index)), 1)
    composite = round((pass_comp * 0.6) + (stab_comp * 0.4), 1)
    status: HealthStatus = (
        "healthy" if composite >= 85.0 else ("watch" if composite >= 65.0 else "at_risk")
    )
    return ProjectHealthScore(
        score=composite,
        status=status,
        runs_analyzed=runs_analyzed,
        pass_rate_component=pass_comp,
        stability_component=stab_comp,
        explanation=(
            f"Composite health {composite}/100 ({status}) from {runs_analyzed} run(s) "
            f"(60% executed pass rate, 40% reliability index)."
        ),
    )


def build_investigation_brief(
    events: Sequence[EventSchemaV1],
    *,
    quality_intelligence: QualityIntelligenceReport | None = None,
) -> InvestigationBrief:
    """Build a deterministic, evidence-cited investigation brief ready for AI triage."""
    failed_evs = [ev for ev in events if ev.status in (EventStatus.FAILED, EventStatus.ERROR)]
    if not failed_evs:
        return InvestigationBrief(
            summary="No failing or errored events require investigation.",
            findings=[],
            citations=[],
            suggested_prompt="All executed tests passed. No failure investigation required.",
        )

    citations: list[InvestigationCitation] = []
    findings: list[str] = []
    for ev in failed_evs[:10]:
        tp = str(ev.metadata.get("traceparent") or f"00-{ev.trace_id}-{ev.span_id}-01")
        citations.append(
            InvestigationCitation(
                event_id=ev.event_id,
                test_case=f"{ev.suite_name}::{ev.test_case}",
                layer=ev.layer,
                traceparent=tp,
                error_fingerprint=ev.error_fingerprint,
                evidence_ids=[ref.evidence_id for ref in ev.evidence],
                evidence_paths=[ref.path for ref in ev.evidence],
            )
        )
        msg = f"{ev.error.error_type}: {ev.error.message}" if ev.error else "Failure without error"
        findings.append(
            f"[{ev.layer.value}/{ev.engine_name}] {ev.suite_name}::{ev.test_case} — "
            f"{msg} (event_id={ev.event_id}, evidence={len(ev.evidence)})"
        )

    origin_hint = ""
    if quality_intelligence is not None and quality_intelligence.root_causes:
        top = quality_intelligence.root_causes[0]
        origin_hint = f" Probable origin: {top.probable_origin_layer.value} ({top.root_cause_key})."

    summary = f"{len(failed_evs)} failing/errored event(s) cited for investigation.{origin_hint}"
    prompt = (
        "Investigate the failures below using only the cited event IDs, traceparents, and "
        "evidence paths. Cite every claim with its event_id or evidence_id."
    )
    return InvestigationBrief(
        summary=summary,
        findings=findings,
        citations=citations,
        suggested_prompt=prompt,
    )


def build_decision_support(
    events: Sequence[EventSchemaV1],
    *,
    historical_run_count: int = 1,
    executed_pass_rate: float = 0.0,
    expected_requirements: Sequence[str] | None = None,
    requirements_inventory: RequirementInventory | None = None,
    expected_layers: Sequence[LayerType] | None = None,
    release_policy: ReleaseGatePolicy | None = None,
    quality_intelligence: QualityIntelligenceReport | None = None,
    domain_intelligence: DomainIntelligenceReport | None = None,
) -> DecisionSupportReport:
    """Build the complete Phase 4 Quality Coverage & Decision Support report."""
    traceability = build_requirements_traceability(
        events,
        expected_requirements=expected_requirements,
        inventory=requirements_inventory,
    )
    gaps = analyze_coverage_gaps(events, traceability, expected_layers=expected_layers)
    decision = evaluate_release_gates(
        events,
        policy=release_policy,
        quality_intelligence=quality_intelligence,
        domain_intelligence=domain_intelligence,
    )
    rel_idx = (
        quality_intelligence.overall_reliability_index
        if quality_intelligence is not None
        else round(executed_pass_rate * 100.0, 1)
    )
    health = compute_project_health(
        runs_analyzed=historical_run_count,
        executed_pass_rate=executed_pass_rate,
        reliability_index=rel_idx,
    )
    brief = build_investigation_brief(events, quality_intelligence=quality_intelligence)
    return DecisionSupportReport(
        requirements_traceability=traceability,
        coverage_gaps=gaps,
        release_decision=decision,
        project_health=health,
        investigation_brief=brief,
    )
