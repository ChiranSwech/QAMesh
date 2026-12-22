"""Dashboard payload builders and self-contained static bundle exporter."""

from __future__ import annotations

import html
import json
import re
import shutil
from pathlib import Path
from typing import Any

from qamesh import __version__
from qamesh.core.config import QAMeshConfig, redact_secrets, redact_text
from qamesh.core.events import (
    EventStatus,
    redact_event,
    redact_path,
    redact_run,
    resolve_evidence_file,
)
from qamesh.core.execution.context import compute_file_sha256
from qamesh.core.plugins import PluginRegistry
from qamesh.core.reporting import (
    analyze_flakiness,
    build_run_report,
    build_standalone_html_from_store,
    build_trace_report,
    compute_quality_trends,
    correlate_trace_evidence,
    format_team_summary_markdown,
    inspect_failure_event,
    load_run_events,
)
from qamesh.core.reporting.reports import LayerSummary, RunReport, read_evidence_excerpt
from qamesh.core.storage import RunStore
from qamesh.core.storage.base import RunEventFacets

LARGE_RUN_AGGREGATE_THRESHOLD = 10_000


def _safe_filename(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]+", "_", name).strip("_") or "artifact"


def is_safe_evidence_path(
    candidate: Path,
    *,
    artifacts_dir: Path,
    root_dir: Path,
) -> bool:
    """Verify an evidence path resides inside the configured artifacts or workspace dir."""
    try:
        resolved = candidate.resolve()
    except OSError:
        return False

    allowed = (artifacts_dir.resolve(), root_dir.resolve())
    return any(resolved == base or base in resolved.parents for base in allowed)


def resolve_dashboard_assets_dir(explicit_dir: Path | None = None) -> Path | None:
    """Locate compiled Vite dashboard assets if available."""
    candidates: list[Path] = []
    if explicit_dir is not None:
        candidates.append(explicit_dir)

    module_dir = Path(__file__).resolve().parent
    candidates.append(module_dir / "static")

    for base in (Path.cwd().resolve(), *module_dir.parents):
        dist_dir = base / "dashboard" / "dist"
        if dist_dir not in candidates:
            candidates.append(dist_dir)

    for candidate in candidates:
        if (candidate / "index.html").is_file():
            return candidate.resolve()
    return None


def build_dashboard_overview(
    cfg: QAMeshConfig,
    store: RunStore,
    registry: PluginRegistry,
    *,
    limit: int = 50,
) -> dict[str, Any]:
    """Assemble overview telemetry, redacted config, engines, runs, and trends."""
    store.initialize()
    runs = store.list_runs(limit=limit)
    trends = compute_quality_trends(store, limit=limit)
    flakiness = analyze_flakiness(store, limit=limit)
    redacted_cfg = redact_secrets(cfg.model_dump(mode="json"))
    engines = [meta.model_dump(mode="json") for meta in registry.list_engines()]

    return {
        "qamesh_version": __version__,
        "project_name": cfg.project_name,
        "environment": cfg.environment,
        "config": redacted_cfg,
        "engines": engines,
        "runs": [redact_run(r).model_dump(mode="json") for r in runs],
        "trends": trends.model_dump(mode="json"),
        "flakiness": flakiness.model_dump(mode="json"),
    }


def build_run_detail_payload(
    store: RunStore,
    run_id: str,
    *,
    evidence_url_map: dict[str, str] | None = None,
    root_dir: Path | None = None,
    allowed_dirs: tuple[Path, ...] | None = None,
    event_limit: int | None = None,
    event_cursor: str | None = None,
    event_filters: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Assemble a run report with full or cursor-paged events and redacted evidence."""
    run = store.get_run(run_id)
    if run is None:
        return None

    page_payload: dict[str, Any] | None = None
    event_facets: RunEventFacets | None = None
    report_scope = "full"
    if event_limit is not None and run.total_events >= LARGE_RUN_AGGREGATE_THRESHOLD:
        aggregate = store.get_run_aggregate_summary(run_id)
        page = store.list_events_page(
            run_id,
            limit=event_limit,
            cursor=event_cursor,
            **(event_filters or {}),
        )
        events = list(page.items)
        report = RunReport(
            run=redact_run(run),
            layers=[LayerSummary.model_validate(layer) for layer in aggregate["layers"]],
            failure_clusters=[],
            spans=[],
            evidence_count=int(aggregate["evidence_count"]),
            evidence_by_kind=dict(aggregate["evidence_by_kind"]),
        )
        page_payload = {
            "limit": event_limit,
            "total_count": page.total_count,
            "next_cursor": page.next_cursor,
            "cursor": event_cursor,
        }
        event_facets = aggregate["event_facets"]
        report_scope = "aggregate"
    elif event_limit is None:
        all_events = load_run_events(store, run)
        report = build_run_report(run, all_events)
        events = all_events
    else:
        all_events = load_run_events(store, run)
        report = build_run_report(run, all_events)
        page = store.list_events_page(
            run_id,
            limit=event_limit,
            cursor=event_cursor,
            **(event_filters or {}),
        )
        events = list(page.items)
        page_payload = {
            "limit": event_limit,
            "total_count": page.total_count,
            "next_cursor": page.next_cursor,
            "cursor": event_cursor,
        }
        event_facets = {
            "tags": sorted({tag for event in all_events for tag in event.tags}),
            "owners": sorted({event.owner for event in all_events if event.owner}),
            "priorities": sorted({event.priority for event in all_events if event.priority}),
            "modules": sorted({event.module for event in all_events if event.module}),
            "features": sorted({event.feature for event in all_events if event.feature}),
            "layers": sorted({event.layer.value for event in all_events}),
            "engines": sorted({event.engine_name for event in all_events}),
        }
    excerpts: dict[str, Any] = {}
    urls: dict[str, str] = {}

    for ev in events:
        for ref in ev.evidence:
            excerpt = read_evidence_excerpt(
                ref,
                max_bytes=32768,
                root_dir=root_dir,
                allowed_dirs=allowed_dirs,
            )
            excerpts[ref.evidence_id] = excerpt.model_dump(mode="json")
            if evidence_url_map is not None:
                if ref.evidence_id in evidence_url_map:
                    urls[ref.evidence_id] = evidence_url_map[ref.evidence_id]
            else:
                urls[ref.evidence_id] = f"/api/evidence/{ref.evidence_id}"

    report_payload = report.model_dump(
        mode="json",
        exclude={"spans"} if page_payload is not None else None,
    )
    if page_payload is not None:
        report_payload["spans"] = []
    payload = {
        "report": report_payload,
        "events": [redact_event(ev, sanitize_paths=True).model_dump(mode="json") for ev in events],
        "evidence_excerpts": excerpts,
        "evidence_urls": urls,
        "report_scope": report_scope,
    }
    if page_payload is not None:
        payload["event_page"] = page_payload
        payload["event_facets"] = event_facets
        focus_event_id = (event_filters or {}).get("event_id")
        if focus_event_id:
            payload["focus_event_id"] = str(focus_event_id)
    return payload


def build_trace_detail_payload(
    store: RunStore,
    trace_id: str,
    *,
    root_dir: Path | None = None,
    allowed_dirs: tuple[Path, ...] | None = None,
) -> dict[str, Any] | None:
    """Assemble TraceReport and CorrelatedEvidence for a W3C trace_id."""
    runs = store.list_runs_by_trace(trace_id)
    events = store.list_events_by_trace(trace_id)
    if not runs and not events:
        return None

    trace_report = build_trace_report(trace_id, runs, events)
    correlated = correlate_trace_evidence(
        store,
        trace_id=trace_id,
        max_excerpt_bytes=16384,
        root_dir=root_dir,
        allowed_dirs=allowed_dirs,
    )
    return {
        "trace_report": trace_report.model_dump(mode="json"),
        "correlated": correlated.model_dump(mode="json"),
    }


def _copy_evidence_safe(
    source_path: Path,
    dest_path: Path,
    *,
    media_type: str,
    expected_sha256: str | None = None,
) -> bool:
    if not source_path.is_file():
        return False
    if expected_sha256 is not None:
        try:
            if compute_file_sha256(source_path) != expected_sha256:
                return False
        except OSError:
            return False
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    if "json" in media_type.lower() or source_path.suffix.lower() == ".json":
        raw_text = source_path.read_text(encoding="utf-8", errors="replace")
        try:
            parsed = json.loads(raw_text)
            redacted = redact_secrets(parsed)
            dest_path.write_text(json.dumps(redacted, indent=2, default=str), encoding="utf-8")
            return True
        except Exception:
            dest_path.write_text(redact_text(raw_text), encoding="utf-8")
            return True
    if (
        media_type.lower().startswith("text/")
        or "xml" in media_type.lower()
        or "javascript" in media_type.lower()
        or source_path.suffix.lower()
        in {
            ".log",
            ".txt",
            ".md",
            ".yaml",
            ".yml",
            ".ndjson",
            ".har",
            ".xml",
            ".csv",
            ".py",
            ".ts",
            ".js",
            ".html",
        }
    ):
        sanitized = redact_text(source_path.read_text(encoding="utf-8", errors="replace"))
        dest_path.write_text(sanitized, encoding="utf-8")
        return True
    shutil.copy2(source_path, dest_path)
    return True


def render_fallback_html(title: str, heading: str, body_html: str) -> str:
    """Render a minimal fallback HTML page when Vite dist assets are absent."""
    safe_title = html.escape(title, quote=True)
    safe_heading = html.escape(heading, quote=True)
    return (
        "<!doctype html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '  <meta charset="utf-8" />\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1.0" />\n'
        f"  <title>{safe_title}</title>\n"
        "  <style>\n"
        "    body { font-family: system-ui, sans-serif; background: #0b1120;\n"
        "           color: #e2e8f0; margin: 2rem; }\n"
        "    .card { background: #111827; border: 1px solid #1f2937;\n"
        "            border-radius: 10px; padding: 1.5rem; max-width: 720px; }\n"
        "    code { background: #1e293b; padding: 0.15rem 0.4rem; border-radius: 4px; }\n"
        "    a { color: #60a5fa; }\n"
        "  </style>\n"
        "</head>\n"
        "<body>\n"
        '  <div class="card">\n'
        f"    <h1>{safe_heading}</h1>\n"
        f"    {body_html}\n"
        "    <p>Build frontend assets with:</p>\n"
        "    <pre><code>pnpm --dir dashboard install &amp;&amp; "
        "pnpm --dir dashboard build</code></pre>\n"
        "  </div>\n"
        "</body>\n"
        "</html>\n"
    )


def export_static_bundle(
    cfg: QAMeshConfig,
    store: RunStore,
    registry: PluginRegistry,
    *,
    output_dir: Path,
    assets_dir: Path | None = None,
    limit: int = 50,
    run_id: str | None = None,
    root_dir: Path | None = None,
) -> dict[str, Any]:
    """Export a self-contained static dashboard bundle (HTML/JS + JSON data + artifacts)."""
    store.initialize()
    resolved_out = output_dir.resolve()
    resolved_out.mkdir(parents=True, exist_ok=True)
    resolved_root = (root_dir or Path.cwd()).resolve()
    resolved_artifacts = (
        cfg.execution.artifacts_dir
        if cfg.execution.artifacts_dir.is_absolute()
        else (resolved_root / cfg.execution.artifacts_dir).resolve()
    )

    data_dir = resolved_out / "data"
    runs_dir = data_dir / "runs"
    traces_dir = data_dir / "traces"
    failures_dir = data_dir / "failures"
    bundle_artifacts_dir = resolved_out / "artifacts"
    for folder in (data_dir, runs_dir, traces_dir, failures_dir, bundle_artifacts_dir):
        folder.mkdir(parents=True, exist_ok=True)

    resolved_assets = resolve_dashboard_assets_dir(assets_dir)
    assets_bundled = False
    if resolved_assets is not None:
        shutil.copytree(resolved_assets, resolved_out, dirs_exist_ok=True)
        assets_bundled = True

    overview = build_dashboard_overview(cfg, store, registry, limit=limit)
    if run_id is not None:
        target = store.get_run(run_id)
        if target is None:
            raise ValueError(f"Run '{run_id}' not found")
        target_runs = [target]
        redacted_target = redact_run(target)
        overview["runs"] = [redacted_target.model_dump(mode="json")]
        trends_obj = overview.get("trends")
        if isinstance(trends_obj, dict):
            recent_pts = trends_obj.get("recent_runs")
            if isinstance(recent_pts, list):
                trends_obj["recent_runs"] = [
                    pt for pt in recent_pts if isinstance(pt, dict) and pt.get("run_id") == run_id
                ]
    else:
        target_runs = store.list_runs(limit=limit)

    evidence_url_map: dict[str, str] = {}
    copied_artifacts = 0
    seen_traces: set[str] = set()
    exported_failures = 0

    for run in target_runs:
        events = load_run_events(store, run)
        for ev in events:
            for ref in ev.evidence:
                src = resolve_evidence_file(
                    ref,
                    root_dir=resolved_root,
                    allowed_dirs=(resolved_artifacts, resolved_root),
                )
                if src is not None and is_safe_evidence_path(
                    src,
                    artifacts_dir=resolved_artifacts,
                    root_dir=resolved_root,
                ):
                    rel_name = f"{ref.evidence_id}_{_safe_filename(redact_path(src.name))}"
                    dest = bundle_artifacts_dir / rel_name
                    if _copy_evidence_safe(
                        src,
                        dest,
                        media_type=ref.media_type,
                        expected_sha256=ref.sha256,
                    ):
                        evidence_url_map[ref.evidence_id] = f"./artifacts/{rel_name}"
                        copied_artifacts += 1

        run_payload = build_run_detail_payload(
            store,
            run.run_id,
            evidence_url_map=evidence_url_map,
            root_dir=resolved_root,
            allowed_dirs=(resolved_artifacts, resolved_root),
        )
        if run_payload is not None:
            (runs_dir / f"{run.run_id}.json").write_text(
                json.dumps(run_payload, indent=2, default=str),
                encoding="utf-8",
            )

        for ev in events:
            if ev.status in (EventStatus.FAILED, EventStatus.ERROR):
                try:
                    inspected = inspect_failure_event(
                        store,
                        run_id=run.run_id,
                        event_id=ev.event_id,
                        root_dir=resolved_root,
                        allowed_dirs=(resolved_artifacts, resolved_root),
                    )
                    (failures_dir / f"{ev.event_id}.json").write_text(
                        json.dumps(inspected.model_dump(mode="json"), indent=2, default=str),
                        encoding="utf-8",
                    )
                    exported_failures += 1
                except ValueError:
                    pass

        if run.trace_id not in seen_traces:
            seen_traces.add(run.trace_id)
            trace_payload = build_trace_detail_payload(
                store,
                run.trace_id,
                root_dir=resolved_root,
                allowed_dirs=(resolved_artifacts, resolved_root),
            )
            if trace_payload is not None:
                (traces_dir / f"{run.trace_id}.json").write_text(
                    json.dumps(trace_payload, indent=2, default=str),
                    encoding="utf-8",
                )

    manifest = {
        **overview,
        "static_mode": True,
        "assets_bundled": assets_bundled,
    }
    (data_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, default=str),
        encoding="utf-8",
    )
    (data_dir / "trends.json").write_text(
        json.dumps(overview["trends"], indent=2, default=str),
        encoding="utf-8",
    )

    standalone_html = build_standalone_html_from_store(
        store,
        project_name=cfg.project_name,
        environment=cfg.environment,
        config_redacted=redact_secrets(cfg.model_dump(mode="json")),
        limit=limit,
        run_id=run_id,
        artifacts_dir=resolved_artifacts,
        root_dir=resolved_root,
    )
    standalone_path = resolved_out / "report.html"
    standalone_path.write_text(standalone_html, encoding="utf-8")

    team_summary_path = resolved_out / "summary.md"
    if target_runs:
        latest_run = target_runs[0]
        latest_events = load_run_events(store, latest_run)
        team_summary = format_team_summary_markdown(build_run_report(latest_run, latest_events))
    else:
        team_summary = (
            "# QAMesh Team Summary\n\nNo QAMesh runs are available in this report bundle yet.\n"
        )
    team_summary_path.write_text(team_summary, encoding="utf-8")

    readme_path = resolved_out / "README.md"
    readme_path.write_text(
        "# QAMesh team report bundle\n\n"
        "Start with [summary.md](summary.md) for the release decision and key findings.\n\n"
        "## Files\n\n"
        "- [index.html](index.html): interactive report dashboard.\n"
        "- [report.html](report.html): portable standalone report.\n"
        "- [data/manifest.json](data/manifest.json): machine-readable overview and history.\n"
        "- `data/runs/`, `data/traces/`, and `data/failures/`: detailed run and evidence data.\n"
        "- `artifacts/`: copied evidence files referenced by the report.\n\n"
        "## Before sharing\n\n"
        "Review screenshots and traces for personal or sensitive data. Text and JSON evidence "
        "is redacted where supported; binary image contents are not automatically scrubbed.\n",
        encoding="utf-8",
    )

    if not assets_bundled:
        (resolved_out / "index.html").write_text(standalone_html, encoding="utf-8")

    return {
        "output_dir": str(resolved_out),
        "assets_bundled": assets_bundled,
        "runs_exported": len(target_runs),
        "traces_exported": len(seen_traces),
        "failures_exported": exported_failures,
        "artifacts_copied": copied_artifacts,
        "index_file": str(resolved_out / "index.html"),
        "standalone_report_file": str(standalone_path),
        "team_summary_file": str(team_summary_path),
        "bundle_readme_file": str(readme_path),
    }
