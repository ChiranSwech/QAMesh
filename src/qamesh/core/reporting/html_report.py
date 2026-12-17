"""Self-contained standalone HTML5 report payload builder and template renderer."""

from __future__ import annotations

import base64
import json
import mimetypes
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from qamesh import __version__
from qamesh.core.config.loader import redact_secrets
from qamesh.core.events.schema_v1 import (
    EventSchemaV1,
    EventStatus,
    EvidenceKind,
    EvidenceRef,
    LayerType,
    RunRecord,
)
from qamesh.core.execution.context import compute_file_sha256
from qamesh.core.reporting.analytics import analyze_flakiness
from qamesh.core.reporting.reports import (
    QualityTrends,
    RunReport,
    RunTrendPoint,
    build_run_report,
    build_trace_report,
    compute_quality_trends,
    correlate_trace_evidence,
    read_evidence_excerpt,
)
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
        return True
    try:
        resolved = candidate.resolve()
    except OSError:
        return False
    return any(resolved == base or base in resolved.parents for base in allowed_dirs)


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
) -> tuple[str | None, int]:
    is_image = ref.kind == EvidenceKind.SCREENSHOT or ref.media_type.lower().startswith("image/")
    if not is_image or remaining_budget <= 0:
        return None, 0

    src_path = Path(ref.path)
    if not src_path.is_file():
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
) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    excerpts: dict[str, dict[str, Any]] = {}
    media_urls: dict[str, str] = {}
    remaining_budget = _TOTAL_INLINE_IMAGE_BUDGET

    for ev in events:
        for ref in ev.evidence:
            if ref.evidence_id not in excerpts:
                excerpt = read_evidence_excerpt(ref, max_bytes=_MAX_EXCERPT_BYTES)
                dumped = excerpt.model_dump(mode="json")
                if isinstance(dumped.get("excerpt"), str):
                    dumped["excerpt"] = redact_secrets(dumped["excerpt"])
                excerpts[ref.evidence_id] = dumped

            if ref.evidence_id not in media_urls:
                data_uri, used = _encode_inline_image(
                    ref,
                    allowed_dirs=allowed_dirs,
                    remaining_budget=remaining_budget,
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
    passed_events = sum(r.run.passed_events for r in reports)
    overall_rate = round(passed_events / total_events, 4) if total_events > 0 else 0.0
    durations = [float(r.run.duration_ms or 0.0) for r in reports]
    avg_dur = round(sum(durations) / len(durations), 3) if durations else 0.0

    layer_totals: dict[str, int] = {}
    layer_passed: dict[str, int] = {}
    fp_agg: dict[str, dict[str, Any]] = {}
    trend_points: list[RunTrendPoint] = []

    for rep in ordered:
        r = rep.run
        rate = round(r.passed_events / r.total_events, 4) if r.total_events > 0 else 0.0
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
                pass_rate=rate,
            )
        )
        for ls in rep.layers:
            key = ls.layer.value
            layer_totals[key] = layer_totals.get(key, 0) + ls.total
            layer_passed[key] = layer_passed.get(key, 0) + ls.passed
        for cl in rep.failure_clusters:
            entry = fp_agg.get(cl.fingerprint)
            if entry is None:
                fp_agg[cl.fingerprint] = {
                    "fingerprint": cl.fingerprint,
                    "error_type": cl.error_type,
                    "message": cl.message,
                    "count": cl.count,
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
    top_fps = sorted(
        fp_agg.values(),
        key=lambda item: (-int(item["count"]), str(item["fingerprint"])),
    )[:10]

    trends = QualityTrends(
        window_size=max(1, len(reports)),
        total_runs=len(reports),
        overall_pass_rate=overall_rate,
        average_duration_ms=avg_dur,
        recent_runs=trend_points,
        layer_pass_rates=layer_pass_rates,
        top_failure_fingerprints=top_fps,
    )
    return trends.model_dump(mode="json")


def _synthesise_flakiness(
    runs: Sequence[RunRecord],
    events_by_run: dict[str, list[EventSchemaV1]],
) -> dict[str, Any]:
    by_key: dict[tuple[str, str, str, str], list[tuple[RunRecord, EventSchemaV1]]] = {}
    for run in reversed(list(runs)):
        for ev in events_by_run.get(run.run_id, []):
            k = (ev.engine_name, ev.layer.value, ev.suite_name, ev.test_case)
            by_key.setdefault(k, []).append((run, ev))

    insights: list[dict[str, Any]] = []
    for (eng, layer_val, suite, case), records in sorted(by_key.items()):
        statuses = [ev.status for _, ev in records]
        transitions = sum(
            1 for idx in range(1, len(statuses)) if statuses[idx] != statuses[idx - 1]
        )
        passed = sum(1 for st in statuses if st == EventStatus.PASSED)
        failed = sum(1 for st in statuses if st == EventStatus.FAILED)
        errored = sum(1 for st in statuses if st == EventStatus.ERROR)
        total = len(statuses)
        classification = "stable"
        if transitions > 0 and passed > 0 and (failed + errored) > 0:
            classification = "flaky"
        elif (failed + errored) > 0 and passed == 0:
            classification = "consistently_failing"

        fps = sorted({ev.error_fingerprint for _, ev in records if ev.error_fingerprint})
        latest_run, latest_ev = records[-1]
        flake_rate = round(transitions / max(1, total - 1), 4) if total > 1 else 0.0
        insights.append(
            {
                "test_key": f"{eng}::{suite}::{case}",
                "engine_name": eng,
                "layer": layer_val,
                "suite_name": suite,
                "test_case": case,
                "total_executions": total,
                "passed_count": passed,
                "failed_count": failed,
                "error_count": errored,
                "transitions": transitions,
                "flake_rate": flake_rate,
                "classification": classification,
                "last_status": latest_ev.status.value,
                "last_run_id": latest_run.run_id,
                "fingerprints": fps,
                "history": [st.value for st in statuses[-20:]],
            }
        )

    return {
        "runs_analyzed": len(runs),
        "total_unique_tests": len(insights),
        "flaky_tests": sum(1 for i in insights if i["classification"] == "flaky"),
        "consistently_failing_tests": sum(
            1 for i in insights if i["classification"] == "consistently_failing"
        ),
        "stable_tests": sum(1 for i in insights if i["classification"] == "stable"),
        "insights": insights,
    }


def _safe_json_for_script_tag(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, separators=(",", ":"), default=str)
    return raw.replace("</", "<\\/")


def load_standalone_template() -> str:
    """Read the packaged standalone HTML5 report template."""
    return _TEMPLATE_PATH.read_text(encoding="utf-8")


def render_standalone_html_payload(payload: dict[str, Any]) -> str:
    """Render a standalone self-contained HTML report from a normalized payload dict."""
    template = load_standalone_template()
    if _PAYLOAD_PLACEHOLDER not in template:
        raise RuntimeError(f"Standalone report template missing '{_PAYLOAD_PLACEHOLDER}' marker")
    redacted = redact_secrets(payload)
    encoded = _safe_json_for_script_tag(redacted)
    return template.replace(_PAYLOAD_PLACEHOLDER, encoded, 1)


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
    excerpts, media_urls = _collect_evidence_bundle(resolved_events, allowed_dirs=allowed_dirs)

    trace_id = report.run.trace_id
    trace_report = build_trace_report(trace_id, [report.run], resolved_events)
    trace_payload = {
        "trace_report": trace_report.model_dump(mode="json"),
        "correlated": {
            "trace_id": trace_id,
            "run_ids": [report.run.run_id],
            "layers_present": [ls.layer.value for ls in trace_report.layers],
            "spans": [sp.model_dump(mode="json") for sp in trace_report.spans],
            "traceparent_links": [
                {
                    "engine": sp.engine_name,
                    "layer": sp.layer.value,
                    "test_case": sp.test_case,
                    "traceparent": sp.traceparent,
                    "correlated_traceparents": sp.correlated_traceparents,
                }
                for sp in trace_report.spans
            ],
            "evidence_items": [],
            "failure_clusters": [
                cl.model_dump(mode="json") for cl in trace_report.failure_clusters
            ],
        },
    }

    flakiness = _synthesise_flakiness([report.run], {report.run.run_id: resolved_events})
    trends = _synthesise_trends_from_runs([report])

    payload: dict[str, Any] = {
        "schema_version": "1.0.0",
        "qamesh_version": __version__,
        "generated_at": datetime.now(UTC).isoformat(),
        "project_name": report.run.project_name,
        "environment": report.run.environment,
        "active_run_id": report.run.run_id,
        "config": redact_secrets(config_redacted or {}),
        "runs": [report.run.model_dump(mode="json")],
        "trends": trends,
        "flakiness": flakiness,
        "run_details": {
            report.run.run_id: {
                "report": report.model_dump(mode="json"),
                "events": [ev.model_dump(mode="json") for ev in resolved_events],
                "evidence_excerpts": excerpts,
                "evidence_urls": media_urls,
            }
        },
        "traces": {trace_id: trace_payload},
    }
    return render_standalone_html_payload(payload)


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
) -> str:
    """Build a multi-run standalone self-contained HTML report directly from RunStore."""
    store.initialize()
    if run_id is not None:
        target = store.get_run(run_id)
        if target is None:
            raise ValueError(f"Run '{run_id}' not found")
        recent_runs = store.list_runs(limit=limit)
        if all(r.run_id != target.run_id for r in recent_runs):
            target_runs = [target, *recent_runs]
        else:
            target_runs = [target, *[r for r in recent_runs if r.run_id != target.run_id]]
    else:
        target_runs = store.list_runs(limit=limit)

    allowed_dirs = tuple(p.resolve() for p in (artifacts_dir, root_dir) if p is not None)
    run_details: dict[str, dict[str, Any]] = {}
    traces: dict[str, dict[str, Any]] = {}
    all_events: list[EventSchemaV1] = []
    events_by_run: dict[str, list[EventSchemaV1]] = {}

    for run in target_runs:
        evs = store.list_events(run.run_id)
        events_by_run[run.run_id] = evs
        all_events.extend(evs)
        rep = build_run_report(run, evs)
        excerpts, media_urls = _collect_evidence_bundle(evs, allowed_dirs=allowed_dirs)
        run_details[run.run_id] = {
            "report": rep.model_dump(mode="json"),
            "events": [ev.model_dump(mode="json") for ev in evs],
            "evidence_excerpts": excerpts,
            "evidence_urls": media_urls,
        }
        if run.trace_id not in traces:
            tr_runs = store.list_runs_by_trace(run.trace_id)
            tr_events = store.list_events_by_trace(run.trace_id)
            tr_rep = build_trace_report(run.trace_id, tr_runs, tr_events)
            corr = correlate_trace_evidence(store, trace_id=run.trace_id, max_excerpt_bytes=16384)
            traces[run.trace_id] = {
                "trace_report": tr_rep.model_dump(mode="json"),
                "correlated": corr.model_dump(mode="json"),
            }

    trends = compute_quality_trends(store, limit=max(1, len(target_runs) or limit))
    flakiness = analyze_flakiness(store, limit=max(1, len(target_runs) or limit))
    flakiness_dump: dict[str, Any] = flakiness.model_dump(mode="json")

    # Attach compact chronological status strips per test key for stability spark-strips
    history_map: dict[str, list[str]] = {}
    for r in reversed(target_runs):
        for ev in events_by_run.get(r.run_id, []):
            key = f"{ev.engine_name}::{ev.suite_name}::{ev.test_case}"
            history_map.setdefault(key, []).append(ev.status.value)
    insights_with_history: list[dict[str, Any]] = []
    for ins in flakiness.insights:
        item = ins.model_dump(mode="json")
        item["history"] = history_map.get(ins.test_key, [])[-20:]
        insights_with_history.append(item)
    flakiness_dump["insights"] = insights_with_history

    payload: dict[str, Any] = {
        "schema_version": "1.0.0",
        "qamesh_version": __version__,
        "generated_at": datetime.now(UTC).isoformat(),
        "project_name": project_name,
        "environment": environment,
        "active_run_id": target_runs[0].run_id if target_runs else None,
        "config": redact_secrets(config_redacted or {}),
        "runs": [r.model_dump(mode="json") for r in target_runs],
        "trends": trends.model_dump(mode="json"),
        "flakiness": flakiness_dump,
        "run_details": run_details,
        "traces": traces,
    }
    return render_standalone_html_payload(payload)
