"""Phase 3 Domain Intelligence: API, performance, a11y, device, and AI eval analytics."""

from __future__ import annotations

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

TrendDirection = Literal["improved", "regressed", "unchanged", "no_baseline"]


class ApiDomainAnalytics(StrictSchemaModel):
    """Aggregated API reliability, latency, and status-code distribution."""

    total_calls: int = Field(ge=0)
    passed: int = Field(ge=0)
    failed: int = Field(ge=0)
    error: int = Field(ge=0)
    error_rate_pct: float = Field(ge=0.0, le=100.0)
    avg_latency_ms: float = Field(ge=0.0)
    p95_latency_ms: float = Field(ge=0.0)
    status_code_counts: dict[str, int] = Field(default_factory=dict[str, int])
    slowest_endpoints: list[dict[str, float | str]] = Field(
        default_factory=list[dict[str, float | str]]
    )


class PerformanceProfileSummary(StrictSchemaModel):
    """Exact profile-level latency and throughput metrics (never falsely merged)."""

    profile_name: str
    avg_ms: float | None = None
    p90_ms: float | None = None
    p95_ms: float | None = None
    rps: float | None = None
    error_rate: float | None = None
    status: EventStatus


class PerformanceDomainAnalytics(StrictSchemaModel):
    """Performance telemetry and optional baseline SLA/latency comparison."""

    profiles_count: int = Field(ge=0)
    profiles: list[PerformanceProfileSummary] = Field(
        default_factory=list[PerformanceProfileSummary]
    )
    p95_profiles_reporting: int = Field(default=0, ge=0)
    p90_profiles_reporting: int = Field(default=0, ge=0)
    avg_profiles_reporting: int = Field(default=0, ge=0)
    rps_profiles_reporting: int = Field(default=0, ge=0)
    error_rate_profiles_reporting: int = Field(default=0, ge=0)
    partial_metrics: bool = False
    avg_ms: float = Field(ge=0.0)
    p90_ms: float = Field(ge=0.0)
    p95_ms: float = Field(ge=0.0)
    mean_of_profile_p95_ms: float | None = None
    rps: float = Field(ge=0.0)
    error_rate: float = Field(ge=0.0, le=1.0)
    sla_passed: int = Field(ge=0)
    sla_failed: int = Field(ge=0)
    percentile_aggregation_basis: Literal["single_profile", "max_of_profile_summaries", "none"] = (
        "none"
    )
    percentile_aggregation_note: str = ""
    rps_aggregation_basis: Literal["single_profile", "unmerged_multiple_profiles", "none"] = "none"
    avg_latency_basis: Literal["single_profile", "mean_of_profile_avgs", "none"] = "none"
    error_rate_basis: Literal["single_profile", "max_of_profile_error_rates", "none"] = "none"
    p95_delta_ms: float | None = None
    p95_delta_pct: float | None = None
    rps_delta: float | None = None
    regression_detected: bool = False


class AccessibilityDomainAnalytics(StrictSchemaModel):
    """WCAG violation summary and baseline trend direction."""

    total_audits: int = Field(ge=0)
    total_violations: int = Field(ge=0)
    critical_count: int = Field(ge=0)
    serious_count: int = Field(ge=0)
    geometry_issues: int = Field(ge=0)
    critical_audits_reporting: int = Field(default=0, ge=0)
    critical_metric_missing: bool = False
    violation_delta: int | None = None
    trend_direction: TrendDirection = "no_baseline"


class DeviceCompatibilityEntry(StrictSchemaModel):
    """Per-device/viewport pass rate summary."""

    profile_name: str
    platform: str
    os_version: str
    viewport: str
    total: int = Field(ge=0)
    passed: int = Field(ge=0)
    failed: int = Field(ge=0)
    error: int = Field(ge=0)
    executed_pass_rate: float = Field(ge=0.0, le=1.0)


class DeviceCompatibilityAnalytics(StrictSchemaModel):
    """Cross-device matrix analytics and disparity detection."""

    devices: list[DeviceCompatibilityEntry] = Field(default_factory=list[DeviceCompatibilityEntry])
    disparity_detected: bool = False
    disparity_note: str = ""


class AIEvalDomainAnalytics(StrictSchemaModel):
    """AI evaluation quality and cost analytics with optional baseline comparison."""

    total_cases: int = Field(ge=0)
    passed_cases: int = Field(ge=0)
    failed_cases: int = Field(ge=0)
    avg_score: float = Field(ge=0.0)
    total_cost_usd: float = Field(ge=0.0)
    total_tokens: int = Field(ge=0)
    cost_per_passed_case: float = Field(ge=0.0)
    score_delta: float | None = None
    cost_delta_usd: float | None = None
    quality_trend: TrendDirection = "no_baseline"


class DomainIntelligenceReport(StrictSchemaModel):
    """Aggregated Phase 3 Domain Intelligence across all active layers."""

    api: ApiDomainAnalytics | None = None
    performance: PerformanceDomainAnalytics | None = None
    accessibility: AccessibilityDomainAnalytics | None = None
    device_compatibility: DeviceCompatibilityAnalytics | None = None
    ai_eval: AIEvalDomainAnalytics | None = None


def _p95(values: Sequence[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, round(0.95 * (len(ordered) - 1))))
    return round(float(ordered[idx]), 3)


def _metric(ev: EventSchemaV1, *keys: str) -> float | None:
    for key in keys:
        val = ev.metrics.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return float(val)
    return None


def analyze_api_domain(events: Sequence[EventSchemaV1]) -> ApiDomainAnalytics | None:
    api_evs = [ev for ev in events if ev.layer == LayerType.API]
    if not api_evs:
        return None
    passed = sum(1 for ev in api_evs if ev.status == EventStatus.PASSED)
    failed = sum(1 for ev in api_evs if ev.status == EventStatus.FAILED)
    error = sum(1 for ev in api_evs if ev.status == EventStatus.ERROR)
    executed = max(1, sum(1 for ev in api_evs if ev.status != EventStatus.SKIPPED))
    durations = [float(ev.duration_ms) for ev in api_evs if ev.duration_ms is not None]
    avg_ms = round(sum(durations) / len(durations), 3) if durations else 0.0
    status_counts: dict[str, int] = defaultdict(int)
    for ev in api_evs:
        code = ev.metadata.get("status_code")
        if code is None and "http_status" in ev.metrics:
            code = int(ev.metrics["http_status"])
        if code is not None:
            status_counts[str(code)] += 1

    slowest = sorted(
        [
            {"test_case": f"{ev.suite_name}::{ev.test_case}", "duration_ms": float(ev.duration_ms)}
            for ev in api_evs
            if ev.duration_ms is not None
        ],
        key=lambda item: -float(item["duration_ms"]),
    )[:5]
    return ApiDomainAnalytics(
        total_calls=len(api_evs),
        passed=passed,
        failed=failed,
        error=error,
        error_rate_pct=round(((failed + error) / executed) * 100.0, 1),
        avg_latency_ms=avg_ms,
        p95_latency_ms=_p95(durations),
        status_code_counts=dict(sorted(status_counts.items())),
        slowest_endpoints=slowest,
    )


def analyze_performance_domain(
    events: Sequence[EventSchemaV1],
    baseline_events: Sequence[EventSchemaV1] | None = None,
) -> PerformanceDomainAnalytics | None:
    perf_evs = [ev for ev in events if ev.layer == LayerType.PERFORMANCE]
    if not perf_evs:
        return None

    profiles: list[PerformanceProfileSummary] = []
    avgs: list[float] = []
    p90s: list[float] = []
    p95s: list[float] = []
    rpss: list[float] = []
    errs: list[float] = []

    for ev in perf_evs:
        p_avg = _metric(ev, "http_req_duration_avg", "avg_ms")
        p_p90 = _metric(ev, "http_req_duration_p90", "p90_ms")
        p_p95 = _metric(ev, "http_req_duration_p95", "p95_ms")
        p_rps = _metric(ev, "http_reqs_rate", "rps")
        p_err = _metric(ev, "http_req_failed_rate", "error_rate")
        profiles.append(
            PerformanceProfileSummary(
                profile_name=f"{ev.suite_name}::{ev.test_case}",
                avg_ms=p_avg,
                p90_ms=p_p90,
                p95_ms=p_p95,
                rps=p_rps,
                error_rate=p_err,
                status=ev.status,
            )
        )
        if p_avg is not None:
            avgs.append(p_avg)
        if p_p90 is not None:
            p90s.append(p_p90)
        if p_p95 is not None:
            p95s.append(p_p95)
        if p_rps is not None:
            rpss.append(p_rps)
        if p_err is not None:
            errs.append(p_err)

    total_profiles = len(perf_evs)
    avg_ms = round(sum(avgs) / len(avgs), 3) if avgs else 0.0
    partial_metrics = any(
        0 < count < total_profiles
        for count in (len(avgs), len(p90s), len(p95s), len(rpss), len(errs))
    )

    if not p95s:
        p95_ms = 0.0
        mean_p95: float | None = None
        pct_basis: Literal["single_profile", "max_of_profile_summaries", "none"] = "none"
        pct_note = "No percentile summary metrics reported."
    elif total_profiles == 1 and len(p95s) == 1:
        p95_ms = round(p95s[0], 3)
        mean_p95 = p95_ms
        pct_basis = "single_profile"
        pct_note = "Exact p95 from single performance profile."
    else:
        p95_ms = round(max(p95s), 3)
        mean_p95 = round(sum(p95s) / len(p95s), 3)
        pct_basis = "max_of_profile_summaries"
        partial_note = (
            f" (partial: {len(p95s)}/{total_profiles} profile(s) reported p95)"
            if len(p95s) < total_profiles
            else ""
        )
        pct_note = (
            "Multiple profiles lack raw latency distributions; reporting conservative max "
            f"of profile p95 summaries rather than a falsely averaged combined p95{partial_note}."
        )

    p90_ms = round(max(p90s), 3) if p90s else 0.0
    if not rpss:
        rps = 0.0
        rps_basis: Literal["single_profile", "unmerged_multiple_profiles", "none"] = "none"
    elif total_profiles == 1 and len(rpss) == 1:
        rps = round(rpss[0], 3)
        rps_basis = "single_profile"
    else:
        # Do not sum RPS blindly across potentially incompatible workloads/windows.
        rps = round(max(rpss), 3)
        rps_basis = "unmerged_multiple_profiles"

    err_rate = round(max(errs), 4) if errs else 0.0
    avg_basis: Literal["single_profile", "mean_of_profile_avgs", "none"] = (
        "none"
        if not avgs
        else ("single_profile" if total_profiles == 1 else "mean_of_profile_avgs")
    )
    err_basis: Literal["single_profile", "max_of_profile_error_rates", "none"] = (
        "none"
        if not errs
        else ("single_profile" if total_profiles == 1 else "max_of_profile_error_rates")
    )
    sla_passed = sum(1 for ev in perf_evs if ev.status == EventStatus.PASSED)
    sla_failed = sum(1 for ev in perf_evs if ev.status in (EventStatus.FAILED, EventStatus.ERROR))

    p95_delta_ms: float | None = None
    p95_delta_pct: float | None = None
    rps_delta: float | None = None
    regressed = sla_failed > 0

    if baseline_events:
        b_perf = [ev for ev in baseline_events if ev.layer == LayerType.PERFORMANCE]
        b_p95s = [
            v for ev in b_perf if (v := _metric(ev, "http_req_duration_p95", "p95_ms")) is not None
        ]
        b_rpss = [v for ev in b_perf if (v := _metric(ev, "http_reqs_rate", "rps")) is not None]
        if total_profiles == 1 and len(b_perf) == 1 and len(b_p95s) == 1 and len(p95s) == 1:
            b_p95 = b_p95s[0]
            p95_delta_ms = round(p95_ms - b_p95, 3)
            if b_p95 > 0:
                p95_delta_pct = round((p95_delta_ms / b_p95) * 100.0, 1)
            if p95_delta_ms > 20.0 and (p95_delta_pct is None or p95_delta_pct >= 10.0):
                regressed = True
        if total_profiles == 1 and len(b_perf) == 1 and len(b_rpss) == 1 and len(rpss) == 1:
            rps_delta = round(rps - b_rpss[0], 3)

    return PerformanceDomainAnalytics(
        profiles_count=total_profiles,
        profiles=profiles,
        p95_profiles_reporting=len(p95s),
        p90_profiles_reporting=len(p90s),
        avg_profiles_reporting=len(avgs),
        rps_profiles_reporting=len(rpss),
        error_rate_profiles_reporting=len(errs),
        partial_metrics=partial_metrics,
        avg_ms=avg_ms,
        p90_ms=p90_ms,
        p95_ms=p95_ms,
        mean_of_profile_p95_ms=mean_p95,
        rps=rps,
        error_rate=err_rate,
        sla_passed=sla_passed,
        sla_failed=sla_failed,
        percentile_aggregation_basis=pct_basis,
        percentile_aggregation_note=pct_note,
        rps_aggregation_basis=rps_basis,
        avg_latency_basis=avg_basis,
        error_rate_basis=err_basis,
        p95_delta_ms=p95_delta_ms,
        p95_delta_pct=p95_delta_pct,
        rps_delta=rps_delta,
        regression_detected=regressed,
    )


def analyze_accessibility_domain(
    events: Sequence[EventSchemaV1],
    baseline_events: Sequence[EventSchemaV1] | None = None,
) -> AccessibilityDomainAnalytics | None:
    a11y_evs = [ev for ev in events if ev.layer == LayerType.ACCESSIBILITY]
    if not a11y_evs:
        return None

    def _sum_counts(evs: Sequence[EventSchemaV1]) -> tuple[int, int, int, int, int]:
        viols = 0
        crit = 0
        serious = 0
        geom = 0
        crit_reporting = 0
        for ev in evs:
            viols += int(_metric(ev, "violations", "violation_count") or 0)
            raw_crit = _metric(ev, "critical", "critical_violations")
            if raw_crit is not None:
                crit_reporting += 1
                crit += int(raw_crit)
            serious += int(_metric(ev, "serious", "serious_violations") or 0)
            geom += int(_metric(ev, "geometry_issues", "layout_issues") or 0)
        return viols, crit, serious, geom, crit_reporting

    viols, crit, serious, geom, crit_reporting = _sum_counts(a11y_evs)
    crit_missing = crit_reporting < len(a11y_evs)
    delta: int | None = None
    trend: TrendDirection = "no_baseline"
    if baseline_events:
        b_a11y = [ev for ev in baseline_events if ev.layer == LayerType.ACCESSIBILITY]
        if b_a11y:
            b_viols, _, _, _, _ = _sum_counts(b_a11y)
            delta = viols - b_viols
            trend = "improved" if delta < 0 else ("regressed" if delta > 0 else "unchanged")

    return AccessibilityDomainAnalytics(
        total_audits=len(a11y_evs),
        total_violations=viols,
        critical_count=crit,
        serious_count=serious,
        geometry_issues=geom,
        critical_audits_reporting=crit_reporting,
        critical_metric_missing=crit_missing,
        violation_delta=delta,
        trend_direction=trend,
    )


def analyze_device_compatibility(
    events: Sequence[EventSchemaV1],
) -> DeviceCompatibilityAnalytics | None:
    buckets: dict[str, list[EventSchemaV1]] = defaultdict(list)
    for ev in events:
        profile = ev.device_info.get("profile_name")
        if isinstance(profile, str) and profile:
            buckets[profile].append(ev)
    if not buckets:
        return None

    devices: list[DeviceCompatibilityEntry] = []
    for name in sorted(buckets):
        evs = buckets[name]
        sample = evs[0].device_info
        platform = str(sample.get("platform") or "web")
        os_ver = str(sample.get("os_version") or "-")
        vw = sample.get("viewport_width")
        vh = sample.get("viewport_height")
        viewport = f"{vw}x{vh}" if vw and vh else "-"
        passed = sum(1 for ev in evs if ev.status == EventStatus.PASSED)
        failed = sum(1 for ev in evs if ev.status == EventStatus.FAILED)
        error = sum(1 for ev in evs if ev.status == EventStatus.ERROR)
        executed = max(1, sum(1 for ev in evs if ev.status != EventStatus.SKIPPED))
        devices.append(
            DeviceCompatibilityEntry(
                profile_name=name,
                platform=platform,
                os_version=os_ver,
                viewport=viewport,
                total=len(evs),
                passed=passed,
                failed=failed,
                error=error,
                executed_pass_rate=round(passed / executed, 4),
            )
        )

    rates = [d.executed_pass_rate for d in devices]
    disparity = len(devices) >= 2 and (max(rates) - min(rates)) > 0.0
    note = (
        f"Pass rate gap detected across devices: "
        f"{round(min(rates) * 100.0, 1)}% to {round(max(rates) * 100.0, 1)}%."
        if disparity
        else (
            "All devices achieved consistent pass rates."
            if len(devices) >= 2
            else "Single device profile executed."
        )
    )
    return DeviceCompatibilityAnalytics(
        devices=devices,
        disparity_detected=disparity,
        disparity_note=note,
    )


def analyze_ai_eval_domain(
    events: Sequence[EventSchemaV1],
    baseline_events: Sequence[EventSchemaV1] | None = None,
) -> AIEvalDomainAnalytics | None:
    eval_evs = [ev for ev in events if ev.layer == LayerType.AI_EVAL]
    if not eval_evs:
        return None

    def _agg(evs: Sequence[EventSchemaV1]) -> tuple[float, float, int]:
        scores = [v for ev in evs if (v := _metric(ev, "score", "overall_score")) is not None]
        avg_s = round(sum(scores) / len(scores), 4) if scores else 0.0
        cost = round(sum(_metric(ev, "cost_usd", "estimated_cost_usd") or 0.0 for ev in evs), 6)
        tokens = int(sum(_metric(ev, "total_tokens", "tokens") or 0 for ev in evs))
        return avg_s, cost, tokens

    passed = sum(1 for ev in eval_evs if ev.status == EventStatus.PASSED)
    failed = sum(1 for ev in eval_evs if ev.status in (EventStatus.FAILED, EventStatus.ERROR))
    avg_score, total_cost, total_tokens = _agg(eval_evs)
    cost_per_pass = round(total_cost / passed, 6) if passed > 0 else 0.0

    score_delta: float | None = None
    cost_delta: float | None = None
    trend: TrendDirection = "no_baseline"
    if baseline_events:
        b_evs = [ev for ev in baseline_events if ev.layer == LayerType.AI_EVAL]
        if b_evs:
            b_score, b_cost, _ = _agg(b_evs)
            score_delta = round(avg_score - b_score, 4)
            cost_delta = round(total_cost - b_cost, 6)
            trend = (
                "improved" if score_delta > 0 else ("regressed" if score_delta < 0 else "unchanged")
            )

    return AIEvalDomainAnalytics(
        total_cases=len(eval_evs),
        passed_cases=passed,
        failed_cases=failed,
        avg_score=avg_score,
        total_cost_usd=total_cost,
        total_tokens=total_tokens,
        cost_per_passed_case=cost_per_pass,
        score_delta=score_delta,
        cost_delta_usd=cost_delta,
        quality_trend=trend,
    )


def build_domain_intelligence(
    events: Sequence[EventSchemaV1],
    *,
    baseline_events: Sequence[EventSchemaV1] | None = None,
) -> DomainIntelligenceReport:
    """Compute Phase 3 Domain Intelligence across all active layers."""
    return DomainIntelligenceReport(
        api=analyze_api_domain(events),
        performance=analyze_performance_domain(events, baseline_events),
        accessibility=analyze_accessibility_domain(events, baseline_events),
        device_compatibility=analyze_device_compatibility(events),
        ai_eval=analyze_ai_eval_domain(events, baseline_events),
    )
