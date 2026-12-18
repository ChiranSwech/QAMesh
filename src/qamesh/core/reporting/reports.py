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


class FailureCluster(StrictSchemaModel):
    """Deterministic grouping of failed/errored events sharing an error_fingerprint."""

    fingerprint: str
    error_type: str
    message: str
    count: int = Field(ge=1)
    engines: list[str]
    layers: list[LayerType]
    test_cases: list[str]
    evidence_paths: list[str]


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
        clusters.append(
            FailureCluster(
                fingerprint=fingerprint,
                error_type=error_type,
                message=message,
                count=len(items),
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


def build_run_report(run: RunRecord, events: Sequence[EventSchemaV1]) -> RunReport:
    """Build a deterministic structured report for a single run."""
    safe_run = redact_run(run)
    safe_events = [redact_event(ev, sanitize_paths=True) for ev in events]
    evidence_count, evidence_by_kind = _count_evidence(safe_events)
    return RunReport(
        run=safe_run,
        layers=_summarize_layers(safe_events),
        failure_clusters=_build_failure_clusters(safe_events),
        spans=_build_span_summaries(safe_events),
        evidence_count=evidence_count,
        evidence_by_kind=evidence_by_kind,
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
            lines.append(
                f"  - [{cluster.fingerprint}] {cluster.error_type}: {cluster.message} "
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
        "",
        "## Layer Breakdown",
        "",
        "| Layer | Total | Passed | Failed | Skipped | Error | Duration (ms) |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for layer in report.layers:
        lines.append(
            f"| `{layer.layer.value}` | {layer.total} | {layer.passed} | {layer.failed} | "
            f"{layer.skipped} | {layer.error} | {layer.duration_ms} |"
        )

    if report.failure_clusters:
        lines.extend(["", "## Failure Clusters", ""])
        for cluster in report.failure_clusters:
            lines.append(
                f"- **`{cluster.fingerprint}`** ({cluster.error_type}, {cluster.count}x): "
                f"{cluster.message}"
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
    pass_rate: float


class QualityTrends(StrictSchemaModel):
    """Deterministic historical pass/flake/failure trends across stored runs."""

    window_size: int = Field(ge=1)
    total_runs: int = Field(ge=0)
    overall_pass_rate: float = Field(ge=0.0, le=1.0)
    average_duration_ms: float = Field(ge=0.0)
    recent_runs: list[RunTrendPoint] = Field(default_factory=list[RunTrendPoint])
    layer_pass_rates: dict[str, float] = Field(default_factory=dict[str, float])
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
        return QualityTrends(
            window_size=limit,
            total_runs=0,
            overall_pass_rate=0.0,
            average_duration_ms=0.0,
        )

    all_events: list[EventSchemaV1] = []
    points: list[RunTrendPoint] = []
    for run in runs:
        all_events.extend(store.list_events(run.run_id))
        rate = round(run.passed_events / run.total_events, 4) if run.total_events > 0 else 0.0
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
                pass_rate=rate,
            )
        )

    total_events = sum(r.total_events for r in runs)
    total_passed = sum(r.passed_events for r in runs)
    overall_pass_rate = round(total_passed / total_events, 4) if total_events > 0 else 0.0
    durations = [r.duration_ms for r in runs if r.duration_ms is not None]
    avg_duration = round(sum(durations) / len(durations), 3) if durations else 0.0

    layer_stats: dict[str, list[EventSchemaV1]] = defaultdict(list)
    for ev in all_events:
        layer_stats[ev.layer.value].append(ev)
    layer_pass_rates: dict[str, float] = {}
    for layer_name in sorted(layer_stats):
        evs = layer_stats[layer_name]
        passed_cnt = sum(1 for ev in evs if ev.status == EventStatus.PASSED)
        layer_pass_rates[layer_name] = round(passed_cnt / len(evs), 4) if evs else 0.0

    clusters = _build_failure_clusters(all_events)
    top_failures = [
        {
            "fingerprint": c.fingerprint,
            "error_type": c.error_type,
            "message": c.message,
            "count": c.count,
            "engines": c.engines,
            "test_cases": c.test_cases,
        }
        for c in clusters[:10]
    ]

    return QualityTrends(
        window_size=limit,
        total_runs=len(runs),
        overall_pass_rate=overall_pass_rate,
        average_duration_ms=avg_duration,
        recent_runs=points,
        layer_pass_rates=layer_pass_rates,
        top_failure_fingerprints=top_failures,
    )
