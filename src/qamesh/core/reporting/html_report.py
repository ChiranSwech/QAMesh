"""Self-contained standalone HTML5 report payload builder and template renderer."""

from __future__ import annotations

import base64
import json
import mimetypes
import re
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from qamesh import __version__
from qamesh.core.config.loader import redact_secrets
from qamesh.core.events.redaction import redact_event, redact_run, resolve_evidence_file
from qamesh.core.events.schema_v1 import (
    EventSchemaV1,
    EvidenceKind,
    EvidenceRef,
    LayerType,
)
from qamesh.core.execution.context import compute_file_sha256
from qamesh.core.reporting.analytics import (
    analyze_flakiness,
    compute_flakiness_from_events,
)
from qamesh.core.reporting.reports import (
    HistoryConfidence,
    QualityTrends,
    RunReport,
    RunTrendPoint,
    build_run_report,
    build_trace_report,
    compute_quality_trends,
    correlate_trace_evidence,
    load_run_events,
    read_evidence_excerpt,
)
from qamesh.core.reporting.requirements_inventory import RequirementInventory
from qamesh.core.storage.base import RunStore

_TEMPLATE_PATH = Path(__file__).resolve().parent / "templates" / "standalone_report.html"
_PAYLOAD_PLACEHOLDER = "__QAMESH_REPORT_JSON__"
_MAX_EXCERPT_BYTES = 65536
_MAX_INLINE_IMAGE_BYTES = 1_500_000
_TOTAL_INLINE_IMAGE_BUDGET = 12_000_000


def _is_within_allowed_dirs(
    candidate: Path,
    allowed_dirs: tuple[Path, ...],
) -> bool:
    if not allowed_dirs:
        return False
    try:
        resolved = candidate.resolve()
        resolved_bases = tuple(base.resolve() for base in allowed_dirs)
    except OSError:
        return False
    return any(resolved == base or base in resolved.parents for base in resolved_bases)


def _guess_image_media_type(path: Path, declared: str) -> str:
    if declared.startswith("image/"):
        return declared
    guessed, _ = mimetypes.guess_type(path.name)
    if guessed and guessed.startswith("image/"):
        return guessed
    suffix = path.suffix.lower()
    if suffix == ".jpg" or suffix == ".jpeg":
        return "image/jpeg"
    if suffix == ".webp":
        return "image/webp"
    if suffix == ".svg":
        return "image/svg+xml"
    return "image/png"


def _encode_inline_image(
    ref: EvidenceRef,
    *,
    allowed_dirs: tuple[Path, ...],
    remaining_budget: int,
    root_dir: Path | None = None,
) -> tuple[str | None, int]:
    is_image = ref.kind == EvidenceKind.SCREENSHOT or ref.media_type.lower().startswith("image/")
    if not is_image or remaining_budget <= 0:
        return None, 0

    src_path = resolve_evidence_file(
        ref,
        root_dir=root_dir,
        allowed_dirs=allowed_dirs,
    )
    if src_path is None or not src_path.is_file():
        return None, 0
    if not _is_within_allowed_dirs(src_path, allowed_dirs):
        return None, 0
    if ref.sha256 is not None:
        try:
            if compute_file_sha256(src_path) != ref.sha256:
                return None, 0
        except OSError:
            return None, 0

    try:
        raw_bytes = src_path.read_bytes()
    except OSError:
        return None, 0

    size = len(raw_bytes)
    if size == 0 or size > _MAX_INLINE_IMAGE_BYTES or size > remaining_budget:
        return None, 0

    mime = _guess_image_media_type(src_path, ref.media_type.lower())
    b64 = base64.b64encode(raw_bytes).decode("ascii")
    return f"data:{mime};base64,{b64}", size


def _collect_evidence_bundle(
    events: Sequence[EventSchemaV1],
    *,
    allowed_dirs: tuple[Path, ...],
    root_dir: Path | None = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    excerpts: dict[str, dict[str, Any]] = {}
    media_urls: dict[str, str] = {}
    remaining_budget = _TOTAL_INLINE_IMAGE_BUDGET
    scoped_allowed = allowed_dirs if allowed_dirs else None

    for ev in events:
        for ref in ev.evidence:
            if ref.evidence_id not in excerpts:
                excerpt = read_evidence_excerpt(
                    ref,
                    max_bytes=_MAX_EXCERPT_BYTES,
                    root_dir=root_dir,
                    allowed_dirs=scoped_allowed,
                )
                dumped = excerpt.model_dump(mode="json")
                if isinstance(dumped.get("excerpt"), str):
                    dumped["excerpt"] = redact_secrets(dumped["excerpt"])
                excerpts[ref.evidence_id] = dumped

            if ref.evidence_id not in media_urls:
                data_uri, used = _encode_inline_image(
                    ref,
                    allowed_dirs=allowed_dirs,
                    remaining_budget=remaining_budget,
                    root_dir=root_dir,
                )
                if data_uri is not None:
                    media_urls[ref.evidence_id] = data_uri
                    remaining_budget -= used

    return excerpts, media_urls


def _synthesise_trends_from_runs(
    reports: Sequence[RunReport],
) -> dict[str, Any]:
    ordered = list(reversed(reports))
    total_events = sum(r.run.total_events for r in reports)
    total_skipped = sum(r.run.skipped_events for r in reports)
    total_executed = max(0, total_events - total_skipped)
    passed_events = sum(r.run.passed_events for r in reports)
    overall_rate = round(passed_events / total_events, 4) if total_events > 0 else 0.0
    executed_rate = round(passed_events / total_executed, 4) if total_executed > 0 else 0.0
    durations = [float(r.run.duration_ms or 0.0) for r in reports]
    avg_dur = round(sum(durations) / len(durations), 3) if durations else 0.0
    runs_with_failures = sum(
        1 for r in reports if r.run.failed_events > 0 or r.run.error_events > 0
    )

    if len(reports) < 2:
        conf: HistoryConfidence = "insufficient"
        note = (
            "Only 1 run recorded (or none). Need at least 2 runs to detect regressions or trends."
        )
    elif len(reports) < 5:
        conf = "low"
        note = f"Based on {len(reports)} runs. Collect 5+ runs for reliable baseline trends."
    elif len(reports) < 10:
        conf = "moderate"
        note = f"Based on {len(reports)} runs. Good directional signal; 10+ runs recommended."
    else:
        conf = "high"
        note = f"Based on {len(reports)} runs. Strong historical baseline."

    layer_totals: dict[str, int] = {}
    layer_executed: dict[str, int] = {}
    layer_passed: dict[str, int] = {}
    fp_agg: dict[str, dict[str, Any]] = {}
    trend_points: list[RunTrendPoint] = []

    for rep in ordered:
        r = rep.run
        executed = max(0, r.total_events - r.skipped_events)
        rate = round(r.passed_events / r.total_events, 4) if r.total_events > 0 else 0.0
        exec_rate = round(r.passed_events / executed, 4) if executed > 0 else 0.0
        warn_cnt = sum(ls.warn for ls in rep.layers)
        trend_points.append(
            RunTrendPoint(
                run_id=r.run_id,
                status=r.status,
                started_at=r.started_at.isoformat(),
                duration_ms=float(r.duration_ms or 0.0),
                total_events=r.total_events,
                passed_events=r.passed_events,
                failed_events=r.failed_events,
                error_events=r.error_events,
                skipped_events=r.skipped_events,
                warn_events=warn_cnt,
                executed_events=executed,
                pass_rate=rate,
                executed_pass_rate=exec_rate,
            )
        )
        for ls in rep.layers:
            key = ls.layer.value
            layer_totals[key] = layer_totals.get(key, 0) + ls.total
            layer_executed[key] = layer_executed.get(key, 0) + max(0, ls.total - ls.skipped)
            layer_passed[key] = layer_passed.get(key, 0) + ls.passed
        for cl in rep.failure_clusters:
            entry = fp_agg.get(cl.fingerprint)
            if entry is None:
                fp_agg[cl.fingerprint] = {
                    "fingerprint": cl.fingerprint,
                    "error_type": cl.error_type,
                    "message": cl.message,
                    "count": cl.count,
                    "severity": cl.severity,
                    "engines": list(cl.engines),
                    "test_cases": list(cl.test_cases),
                }
            else:
                entry["count"] = int(entry["count"]) + cl.count
                entry["engines"] = sorted({*entry["engines"], *cl.engines})
                entry["test_cases"] = sorted({*entry["test_cases"], *cl.test_cases})

    layer_pass_rates = {
        layer: round(layer_passed[layer] / total, 4)
        for layer, total in sorted(layer_totals.items())
        if total > 0
    }
    layer_executed_pass_rates = {
        layer: round(layer_passed[layer] / exec_total, 4)
        for layer, exec_total in sorted(layer_executed.items())
        if exec_total > 0
    }
    top_fps = sorted(
        fp_agg.values(),
        key=lambda item: (-int(item["count"]), str(item["fingerprint"])),
    )[:10]

    trends = QualityTrends(
        window_size=max(1, len(reports)),
        total_runs=len(reports),
        executed_events=total_executed,
        skipped_events=total_skipped,
        overall_pass_rate=overall_rate,
        executed_pass_rate=executed_rate,
        average_duration_ms=avg_dur,
        history_confidence=conf,
        history_note=note,
        runs_with_failures=runs_with_failures,
        recent_runs=trend_points,
        layer_pass_rates=layer_pass_rates,
        layer_executed_pass_rates=layer_executed_pass_rates,
        top_failure_fingerprints=top_fps,
    )
    return trends.model_dump(mode="json")


def _safe_json_for_script_tag(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, separators=(",", ":"), default=str)
    return raw.replace("</", "<\\/")


def _report_customization(
    config_redacted: dict[str, Any] | None,
    *,
    root_dir: Path | None,
) -> tuple[dict[str, str], list[dict[str, str]]]:
    config = config_redacted or {}
    raw_branding = config.get("report_branding", {})
    branding = cast(dict[str, Any], raw_branding) if isinstance(raw_branding, dict) else {}
    output = {
        "name": str(branding.get("name") or "QAMesh Quality Report")[:120],
        "subtitle": str(
            branding.get("subtitle") or "Standalone Hybrid Execution & Evidence Report"
        )[:200],
        "logo_text": str(branding.get("logo_text") or "QM")[:4],
        "accent_color": str(branding.get("accent_color") or "#6366f1"),
    }
    if not re.fullmatch(r"#[0-9A-Fa-f]{6}", output["accent_color"]):
        output["accent_color"] = "#6366f1"
    logo_raw = branding.get("logo_path")
    if isinstance(logo_raw, str) and logo_raw:
        candidate = Path(logo_raw)
        if not candidate.is_absolute() and root_dir is not None:
            candidate = root_dir / candidate
        try:
            if candidate.is_file() and candidate.stat().st_size <= 1_000_000:
                data = candidate.read_bytes()
                if data.startswith(b"\x89PNG\r\n\x1a\n"):
                    mime = "image/png"
                elif data.startswith(b"\xff\xd8\xff"):
                    mime = "image/jpeg"
                else:
                    mime = ""
                if mime and data:
                    output["logo_data_uri"] = (
                        f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"
                    )
        except OSError:
            pass

    raw_columns = config.get("report_columns", [])
    columns: list[dict[str, str]] = []
    if isinstance(raw_columns, list):
        allowed = re.compile(
            r"^(status|test_case|test_id|owner|priority|module|feature|engine_name|layer|"
            r"suite_name|environment|duration_ms|error_fingerprint|metadata\.[A-Za-z0-9_.-]+)$"
        )
        for raw_column in cast(list[Any], raw_columns)[:32]:
            if not isinstance(raw_column, dict):
                continue
            column = cast(dict[str, Any], raw_column)
            label, source = column.get("label"), column.get("source")
            if (
                isinstance(label, str)
                and label.strip()
                and isinstance(source, str)
                and allowed.fullmatch(source)
            ):
                columns.append({"label": label.strip()[:80], "source": source})
    if not columns:
        columns = [
            {"label": "Status", "source": "status"},
            {"label": "Test", "source": "test_case"},
            {"label": "Owner", "source": "owner"},
            {"label": "Priority", "source": "priority"},
            {"label": "Module", "source": "module"},
            {"label": "Feature", "source": "feature"},
            {"label": "Engine", "source": "engine_name"},
            {"label": "Duration (ms)", "source": "duration_ms"},
        ]
    return output, columns


def _portable_config(config: dict[str, Any] | None) -> dict[str, Any]:
    safe = cast(dict[str, Any], redact_secrets(config or {}))
    branding = safe.get("report_branding")
    if isinstance(branding, dict):
        cast(dict[str, Any], branding).pop("logo_path", None)
    return safe


def load_standalone_template() -> str:
    """Read the packaged standalone HTML5 report template."""
    return _TEMPLATE_PATH.read_text(encoding="utf-8")


def render_standalone_html_payload(
    payload: dict[str, Any],
    *,
    already_redacted: bool = False,
) -> str:
    """Render a standalone self-contained HTML report from a normalized payload dict."""
    template = load_standalone_template()
    if _PAYLOAD_PLACEHOLDER not in template:
        raise RuntimeError(f"Standalone report template missing '{_PAYLOAD_PLACEHOLDER}' marker")
    safe_payload = payload if already_redacted else redact_secrets(payload)
    safe_payload = _deduplicate_standalone_payload(safe_payload)
    encoded = _safe_json_for_script_tag(safe_payload)
    return template.replace(_PAYLOAD_PLACEHOLDER, encoded, 1)


def _deduplicate_standalone_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Remove report/trace copies of event summaries represented in the canonical payload."""
    compact = dict(payload)
    raw_details = compact.get("run_details")
    if isinstance(raw_details, dict):
        details = cast(dict[str, Any], raw_details)
        for detail in details.values():
            if not isinstance(detail, dict):
                continue
            detail_map = cast(dict[str, Any], detail)
            raw_report = detail_map.get("report")
            if isinstance(raw_report, dict):
                cast(dict[str, Any], raw_report).pop("spans", None)
    raw_traces = compact.get("traces")
    if isinstance(raw_traces, dict):
        traces = cast(dict[str, Any], raw_traces)
        for trace in traces.values():
            if not isinstance(trace, dict):
                continue
            trace_map = cast(dict[str, Any], trace)
            raw_report = trace_map.get("trace_report")
            if isinstance(raw_report, dict):
                report_map = cast(dict[str, Any], raw_report)
                keep_spans: Any = report_map.get("spans", [])
                report_map.clear()
                report_map["spans"] = keep_spans
            raw_correlated = trace_map.get("correlated")
            if isinstance(raw_correlated, dict):
                correlated_map = cast(dict[str, Any], raw_correlated)
                layers: Any = correlated_map.get("layers_present", [])
                correlated_map.clear()
                correlated_map["layers_present"] = layers
    return compact


def _event_to_synthetic(report: RunReport) -> list[EventSchemaV1]:
    synthetic: list[EventSchemaV1] = []
    for sp in report.spans:
        synthetic.append(
            EventSchemaV1(
                event_id=sp.event_id,
                run_id=sp.run_id,
                trace_id=sp.trace_id,
                span_id=sp.span_id,
                parent_span_id=sp.parent_span_id,
                engine_name=sp.engine_name,
                layer=LayerType(sp.layer),
                suite_name=sp.suite_name,
                test_case=sp.test_case,
                status=sp.status,
                duration_ms=sp.duration_ms,
                environment=report.run.environment,
                evidence=sp.evidence,
                error_fingerprint=sp.error_fingerprint,
                metadata={
                    "traceparent": sp.traceparent,
                    "correlated_traceparents": sp.correlated_traceparents,
                },
            )
        )
    return synthetic


def format_run_report_html(
    report: RunReport,
    events: Sequence[EventSchemaV1] | None = None,
    *,
    config_redacted: dict[str, Any] | None = None,
    artifacts_dir: Path | None = None,
    root_dir: Path | None = None,
) -> str:
    """Render a single RunReport (and optional raw EventSchemaV1 records) as standalone HTML."""
    resolved_events = list(events) if events is not None else _event_to_synthetic(report)
    allowed_dirs = tuple(p.resolve() for p in (artifacts_dir, root_dir) if p is not None)
    excerpts, media_urls = _collect_evidence_bundle(
        resolved_events,
        allowed_dirs=allowed_dirs,
        root_dir=root_dir,
    )

    trace_id = report.run.trace_id
    trace_report = build_trace_report(trace_id, [report.run], resolved_events)
    trace_payload = {
        "trace_report": {
            "spans": [span.model_dump(mode="json") for span in trace_report.spans],
        },
        "correlated": {
            "layers_present": [ls.layer.value for ls in trace_report.layers],
        },
    }

    flakiness = compute_flakiness_from_events(
        resolved_events,
        runs_analyzed=1,
        run_provenance={report.run.run_id: report.run.provenance},
    ).model_dump(mode="json")
    trends = _synthesise_trends_from_runs([report])

    payload: dict[str, Any] = {
        "schema_version": "1.0.0",
        "qamesh_version": __version__,
        "generated_at": datetime.now(UTC).isoformat(),
        "project_name": report.run.project_name,
        "environment": report.run.environment,
        "active_run_id": report.run.run_id,
        "config": _portable_config(config_redacted),
        "runs": [redact_run(report.run).model_dump(mode="json")],
        "trends": trends,
        "flakiness": flakiness,
        "run_details": {
            report.run.run_id: {
                "report": report.model_dump(mode="json"),
                "events": [
                    redact_event(ev, sanitize_paths=True).model_dump(mode="json")
                    for ev in resolved_events
                ],
                "evidence_excerpts": excerpts,
                "evidence_urls": media_urls,
            }
        },
        "traces": {trace_id: trace_payload},
    }
    payload["report_branding"], payload["report_columns"] = _report_customization(
        config_redacted,
        root_dir=root_dir,
    )
    return render_standalone_html_payload(payload, already_redacted=True)


def build_standalone_html_from_store(
    store: RunStore,
    *,
    project_name: str = "qamesh-project",
    environment: str = "local",
    config_redacted: dict[str, Any] | None = None,
    limit: int = 30,
    run_id: str | None = None,
    artifacts_dir: Path | None = None,
    root_dir: Path | None = None,
    requirements_inventory: RequirementInventory | None = None,
    event_limit: int | None = None,
) -> str:
    """Build a multi-run standalone self-contained HTML report directly from RunStore.

    ``event_limit`` bounds embedded event and trace detail per run while preserving complete
    run summaries and history metrics. Omit it to include full offline detail.
    """
    if event_limit is not None and not 1 <= event_limit <= 10_000:
        raise ValueError("Standalone event limit must be between 1 and 10000")
    store.initialize()
    if run_id is not None:
        target = store.get_run(run_id)
        if target is None:
            raise ValueError(f"Run '{run_id}' not found")
        recent_runs = store.list_runs(limit=limit)
        target_outside_recent = all(r.run_id != target.run_id for r in recent_runs)
        if target_outside_recent:
            target_runs = [target, *recent_runs]
        else:
            target_runs = [target, *[r for r in recent_runs if r.run_id != target.run_id]]
    else:
        recent_runs = store.list_runs(limit=limit)
        target_outside_recent = False
        target_runs = recent_runs

    allowed_dirs = tuple(p.resolve() for p in (artifacts_dir, root_dir) if p is not None)
    run_details: dict[str, dict[str, Any]] = {}
    traces: dict[str, dict[str, Any]] = {}
    events_by_run: dict[str, list[EventSchemaV1]] = {}
    detail_events_by_run: dict[str, list[EventSchemaV1]] = {}

    total_target_runs = len(target_runs)
    for idx, run in enumerate(target_runs):
        evs = load_run_events(store, run)
        events_by_run[run.run_id] = evs
        detail_events = evs if event_limit is None else evs[:event_limit]
        detail_events_by_run[run.run_id] = detail_events
        prev_run = target_runs[idx + 1] if idx + 1 < total_target_runs else None
        prev_evs = store.list_events(prev_run.run_id) if prev_run is not None else None
        rep = build_run_report(
            run,
            evs,
            baseline_run=prev_run,
            baseline_events=prev_evs,
            historical_run_count=total_target_runs,
            requirements_inventory=requirements_inventory,
        )
        excerpts, media_urls = _collect_evidence_bundle(detail_events, allowed_dirs=allowed_dirs)
        report_payload = rep.model_dump(mode="json")
        report_payload.pop("spans", None)
        run_details[run.run_id] = {
            "report": report_payload,
            "events": [
                redact_event(ev, sanitize_paths=True).model_dump(mode="json")
                for ev in detail_events
            ],
            "evidence_excerpts": excerpts,
            "evidence_urls": media_urls,
            "event_export": {
                "total_count": len(evs),
                "included_count": len(detail_events),
                "truncated": len(detail_events) < len(evs),
            },
        }

    relevant_trace_ids = {
        event.trace_id for run_events in detail_events_by_run.values() for event in run_events
    }
    detail_events_by_trace: dict[str, list[EventSchemaV1]] = {}
    if event_limit is not None:
        for run_events in detail_events_by_run.values():
            for event in run_events:
                detail_events_by_trace.setdefault(event.trace_id, []).append(event)

    for trace_id in sorted(relevant_trace_ids):
        tr_runs = store.list_runs_by_trace(trace_id)
        if event_limit is None:
            tr_events = store.list_events_by_trace(trace_id)
            corr = correlate_trace_evidence(
                store,
                trace_id=trace_id,
                max_excerpt_bytes=16384,
                root_dir=root_dir,
                allowed_dirs=allowed_dirs or None,
            )
            layers_present = corr.layers_present
        else:
            tr_events = detail_events_by_trace.get(trace_id, [])
            layers_present = sorted({event.layer.value for event in tr_events})
        tr_rep = build_trace_report(trace_id, tr_runs, tr_events)
        traces[trace_id] = {
            "trace_report": {
                "spans": [span.model_dump(mode="json") for span in tr_rep.spans],
            },
            "correlated": {"layers_present": layers_present},
        }

    if target_outside_recent:
        target_reports = [
            build_run_report(
                r,
                events_by_run.get(r.run_id, []),
                requirements_inventory=requirements_inventory,
            )
            for r in target_runs
        ]
        trends_dump: dict[str, Any] = _synthesise_trends_from_runs(target_reports)
        ordered_runs = sorted(target_runs, key=lambda r: (r.started_at, r.run_id))
        ordered_events = [ev for r in ordered_runs for ev in events_by_run.get(r.run_id, [])]
        flakiness = compute_flakiness_from_events(
            ordered_events,
            runs_analyzed=len(ordered_runs),
            run_provenance={run.run_id: run.provenance for run in ordered_runs},
        )
    else:
        trends = compute_quality_trends(store, limit=limit)
        trends_dump = trends.model_dump(mode="json")
        flakiness = analyze_flakiness(store, limit=limit)
    flakiness_dump: dict[str, Any] = flakiness.model_dump(mode="json")

    payload: dict[str, Any] = {
        "schema_version": "1.0.0",
        "qamesh_version": __version__,
        "generated_at": datetime.now(UTC).isoformat(),
        "project_name": project_name,
        "environment": environment,
        "active_run_id": target_runs[0].run_id if target_runs else None,
        "config": _portable_config(config_redacted),
        "runs": [redact_run(r).model_dump(mode="json") for r in target_runs],
        "trends": trends_dump,
        "flakiness": flakiness_dump,
        "run_details": run_details,
        "traces": traces,
    }
    payload["report_branding"], payload["report_columns"] = _report_customization(
        config_redacted,
        root_dir=root_dir,
    )
    return render_standalone_html_payload(payload, already_redacted=True)
