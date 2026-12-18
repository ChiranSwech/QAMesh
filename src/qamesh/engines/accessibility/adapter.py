"""Accessibility engine adapter (in-session axe-core + geometry + optional Pa11y)."""

from __future__ import annotations

import importlib.util
import json
import re
import threading
import urllib.parse
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from qamesh.core.config import redact_secrets
from qamesh.core.config.loader import redact_text
from qamesh.core.contracts.engine import (
    EngineAdapter,
    EngineCapability,
    EngineContext,
    EngineMetadata,
    EngineResult,
    ExecutionRequest,
)
from qamesh.core.events.schema_v1 import (
    EventSchemaV1,
    EventStatus,
    EvidenceKind,
    EvidenceRef,
    ExecutionError,
    LayerType,
    RunStatus,
    new_span_id,
)
from qamesh.core.events.trace import (
    TRACEPARENT_HEADER,
    TRACESTATE_HEADER,
    extract_origin,
    format_traceparent,
    format_tracestate,
    should_propagate_trace,
)
from qamesh.core.execution.context import compute_file_sha256
from qamesh.core.execution.locks import hold_session_lock
from qamesh.core.plugins.hookspecs import hookimpl
from qamesh.engines.accessibility.models import (
    A11yDeviceProfile,
    A11yTargetSpec,
    AccessibilityEngineOptions,
)
from qamesh.engines.accessibility.pa11y_bridge import run_pa11y_bridge
from qamesh.engines.accessibility.scanner import audit_playwright_page, filter_blocking_findings
from qamesh.engines.playwright.adapter import execute_web_action


def _safe_slug(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]+", "_", name).strip("_")[:80] or "a11y_target"


def _resolve_device_profiles(opts: AccessibilityEngineOptions) -> list[A11yDeviceProfile]:
    if not opts.device_profiles:
        return [A11yDeviceProfile(name="desktop_default")]
    if not opts.target_profiles:
        return list(opts.device_profiles)
    by_name = {p.name: p for p in opts.device_profiles}
    selected: list[A11yDeviceProfile] = []
    for target in opts.target_profiles:
        if target not in by_name:
            raise ValueError(f"Unknown accessibility target_profile '{target}'")
        selected.append(by_name[target])
    return selected


def _resolve_target_url(raw_url: str, base_url: str | None) -> str:
    if base_url and not urllib.parse.urlparse(raw_url).scheme:
        return urllib.parse.urljoin(base_url.rstrip("/") + "/", raw_url.lstrip("/"))
    return raw_url


class AccessibilityEngineAdapter:
    """Playwright (axe-core or built-in WCAG) + DOM geometry + optional Pa11y adapter."""

    def __init__(self) -> None:
        self._setup_lock = threading.Lock()
        self._setup_depth = 0

    @property
    def metadata(self) -> EngineMetadata:
        return EngineMetadata(
            name="accessibility",
            version="0.1.0",
            layer=LayerType.ACCESSIBILITY,
            description=(
                "Accessibility engine running in-session WCAG checks (axe-core when installed, "
                "otherwise qamesh-builtin-wcag) and DOM geometry checks across multi-device "
                "profiles, plus optional Pa11y CLI audits."
            ),
            capabilities=frozenset(
                {
                    EngineCapability.EXECUTE,
                    EngineCapability.DISCOVER,
                    EngineCapability.TRACING,
                    EngineCapability.SCREENSHOTS,
                    EngineCapability.ACCESSIBILITY,
                }
            ),
        )

    def validate_config(self, config: dict[str, Any]) -> None:
        AccessibilityEngineOptions.model_validate(config)

    def setup(self, context: EngineContext) -> None:
        with self._setup_lock:
            self._setup_depth += 1
        context.shared_state["accessibility_setup_ran"] = True

    def execute(self, request: ExecutionRequest, context: EngineContext) -> EngineResult:
        with self._setup_lock:
            if self._setup_depth <= 0:
                raise RuntimeError("AccessibilityEngineAdapter.execute called before setup()")

        opts = AccessibilityEngineOptions.model_validate(request.options)
        resolved_mode = "pa11y" if opts.mode == "pa11y" or opts.pa11y_command else "playwright_axe"
        if resolved_mode == "pa11y":
            return run_pa11y_bridge(opts, request, context)

        if importlib.util.find_spec("playwright") is None:
            raise RuntimeError(
                "Playwright is not installed. Install with: pip install 'qamesh[accessibility]'"
            )

        targets = list(opts.targets)
        if not targets and opts.base_url:
            targets = [A11yTargetSpec(name="home", url=opts.base_url)]
        if request.test_filters:
            targets = [
                t
                for t in targets
                if any(
                    f.lower() in t.name.lower() or f.lower() in t.url.lower()
                    for f in request.test_filters
                )
            ]

        if not targets:
            raise ValueError(
                "Accessibility engine requires at least one entry in 'targets' or 'base_url'"
            )

        lock_resource: str | None = None
        if opts.session_id:
            lock_resource = f"playwright:{opts.browser}:{opts.session_id}"
        elif opts.storage_state_path:
            lock_resource = f"playwright:storage:{Path(opts.storage_state_path).resolve()}"

        lock_ctx = (
            hold_session_lock(
                context.session_locks,
                lock_resource,
                context.run_id,
            )
            if lock_resource is not None
            else hold_session_lock(None, "", context.run_id)
        )
        with lock_ctx:
            return self._run_playwright_axe_matrix(opts, targets, request, context)

    def _run_playwright_axe_matrix(
        self,
        opts: AccessibilityEngineOptions,
        targets: list[A11yTargetSpec],
        request: ExecutionRequest,
        context: EngineContext,
    ) -> EngineResult:
        from playwright.sync_api import sync_playwright

        profiles = _resolve_device_profiles(opts)
        root_span = new_span_id()
        events: list[EventSchemaV1] = []

        pw = sync_playwright().start()
        browser = None
        try:
            launcher = getattr(pw, opts.browser)
            launch_kwargs: dict[str, Any] = {"headless": opts.headless}
            if opts.executable_path:
                launch_kwargs["executable_path"] = opts.executable_path
            if opts.channel:
                launch_kwargs["channel"] = opts.channel
            browser = launcher.launch(**launch_kwargs)

            for profile in profiles:
                events.extend(
                    self._audit_profile_session(
                        browser=browser,
                        profile=profile,
                        targets=targets,
                        opts=opts,
                        request=request,
                        context=context,
                        root_span=root_span,
                    )
                )
        finally:
            if browser is not None:
                browser.close()
            pw.stop()

        if any(e.status == EventStatus.ERROR for e in events):
            run_status = RunStatus.ERROR
            exit_code = 2
        elif any(e.status == EventStatus.FAILED for e in events):
            run_status = RunStatus.FAILED
            exit_code = 1
        else:
            run_status = RunStatus.PASSED
            exit_code = 0

        return EngineResult(
            engine_name="accessibility",
            status=run_status,
            events=events,
            exit_code=exit_code,
            summary={
                "mode": "playwright_axe",
                "profiles": [p.name for p in profiles],
                "events": len(events),
            },
        )

    def _audit_profile_session(
        self,
        *,
        browser: Any,
        profile: A11yDeviceProfile,
        targets: list[A11yTargetSpec],
        opts: AccessibilityEngineOptions,
        request: ExecutionRequest,
        context: EngineContext,
        root_span: str,
    ) -> list[EventSchemaV1]:
        ctx_kwargs: dict[str, Any] = {
            "viewport": {"width": profile.viewport_width, "height": profile.viewport_height},
            "is_mobile": profile.is_mobile,
            "has_touch": profile.has_touch,
            "device_scale_factor": profile.device_scale_factor,
        }
        if opts.base_url:
            ctx_kwargs["base_url"] = opts.base_url
        if profile.locale:
            ctx_kwargs["locale"] = profile.locale
        if opts.extra_http_headers:
            ctx_kwargs["extra_http_headers"] = dict(opts.extra_http_headers)
        if opts.storage_state_path:
            ctx_kwargs["storage_state"] = opts.storage_state_path

        rem_s = context.remaining_timeout(opts.timeout_ms / 1000.0)
        effective_timeout_ms = (
            max(100, round(rem_s * 1000.0)) if rem_s is not None else opts.timeout_ms
        )
        browser_context = browser.new_context(**ctx_kwargs)
        browser_context.set_default_timeout(effective_timeout_ms)

        active_span_holder: list[str] = [root_span]
        correlated_traceparents_holder: list[set[str]] = [set()]
        if opts.propagate_traceparent:
            tracestate = format_tracestate(request.run_id)
            allowed_origins: set[str] = {
                origin
                for item in opts.trace_propagate_origins
                if (origin := extract_origin(item)) is not None
            }
            for candidate_url in [
                opts.base_url,
                *(_resolve_target_url(t.url, opts.base_url) for t in targets),
            ]:
                if (origin := extract_origin(candidate_url)) is not None:
                    allowed_origins.add(origin)

            def _route_handler(route: Any, pw_req: Any) -> None:
                if should_propagate_trace(
                    pw_req.url,
                    allowed_origins,
                    opts.trace_propagate_all,
                ):
                    headers = dict(pw_req.headers)
                    lower_keys = {k.lower() for k in headers}
                    if TRACEPARENT_HEADER not in lower_keys:
                        headers[TRACEPARENT_HEADER] = format_traceparent(
                            request.trace_id,
                            active_span_holder[0],
                        )
                    if TRACESTATE_HEADER not in lower_keys:
                        headers[TRACESTATE_HEADER] = tracestate
                    route.continue_(headers=headers)
                else:
                    route.continue_()

            browser_context.route("**/*", _route_handler)

        def _on_a11y_response(resp: Any) -> None:
            headers = getattr(resp, "headers", None)
            if isinstance(headers, dict):
                for k, v in headers.items():
                    if str(k).lower() == TRACEPARENT_HEADER and isinstance(v, str) and v.strip():
                        correlated_traceparents_holder[0].add(v.strip())

        browser_context.on("response", _on_a11y_response)

        page = browser_context.new_page()
        console_errors: list[str] = []
        page_errors: list[str] = []
        page.on(
            "console",
            lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
        )
        page.on("pageerror", lambda exc: page_errors.append(str(exc)))

        results: list[EventSchemaV1] = []
        try:
            prelude_dir = context.artifacts_dir / _safe_slug(profile.name)
            prelude_dir.mkdir(parents=True, exist_ok=True)
            setup_evidence: list[EvidenceRef] = []

            for step_idx, step in enumerate(opts.setup_actions, start=1):
                context.check_cancelled()
                step_rem_s = context.remaining_timeout(opts.timeout_ms / 1000.0)
                if step_rem_s is not None and step_rem_s <= 0.0:
                    raise TimeoutError("Accessibility setup exceeded remaining run deadline")
                step_timeout_ms = (
                    max(1, round(step_rem_s * 1000.0))
                    if step_rem_s is not None
                    else opts.timeout_ms
                )
                execute_web_action(
                    page=page,
                    step=step,
                    default_timeout_ms=step_timeout_ms,
                    artifacts_dir=prelude_dir,
                    slug="setup",
                    span_id=root_span,
                    step_idx=step_idx,
                    console_errors=console_errors,
                    page_errors=page_errors,
                    evidence_out=setup_evidence,
                )

            for target in targets:
                context.check_cancelled()
                span_id = new_span_id()
                active_span_holder[0] = span_id
                correlated_traceparents_holder[0] = set()
                ev = self._audit_single_target(
                    page=page,
                    profile=profile,
                    target=target,
                    opts=opts,
                    request=request,
                    context=context,
                    root_span=root_span,
                    span_id=span_id,
                    console_errors=console_errors,
                    page_errors=page_errors,
                    correlated_traceparents=correlated_traceparents_holder[0],
                )
                context.emit(ev)
                results.append(ev)
        finally:
            browser_context.close()

        return results

    def _audit_single_target(
        self,
        *,
        page: Any,
        profile: A11yDeviceProfile,
        target: A11yTargetSpec,
        opts: AccessibilityEngineOptions,
        request: ExecutionRequest,
        context: EngineContext,
        root_span: str,
        span_id: str,
        console_errors: list[str],
        page_errors: list[str],
        correlated_traceparents: set[str] | None = None,
    ) -> EventSchemaV1:
        started_at = datetime.now(UTC)
        resolved_url = _resolve_target_url(target.url, opts.base_url)
        traceparent = (
            format_traceparent(request.trace_id, span_id) if opts.propagate_traceparent else None
        )
        case_slug = _safe_slug(f"{target.name}_{profile.name}")
        target_dir = context.artifacts_dir / case_slug
        target_dir.mkdir(parents=True, exist_ok=True)

        evidence_refs: list[EvidenceRef] = []
        status = EventStatus.PASSED
        error_obj: ExecutionError | None = None
        audit_report: dict[str, Any] = {}
        metrics: dict[str, float] = {}

        rem_s = context.remaining_timeout(opts.timeout_ms / 1000.0)
        if rem_s is not None and rem_s <= 0.0:
            raise TimeoutError("Accessibility audit exceeded remaining run deadline")
        effective_timeout_ms = (
            max(1, round(rem_s * 1000.0)) if rem_s is not None else opts.timeout_ms
        )
        page.set_default_timeout(effective_timeout_ms)

        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

        try:
            page.goto(resolved_url, wait_until="load", timeout=effective_timeout_ms)
            for step_idx, step in enumerate(target.setup_actions, start=1):
                context.check_cancelled()
                step_rem_s = context.remaining_timeout(opts.timeout_ms / 1000.0)
                if step_rem_s is not None and step_rem_s <= 0.0:
                    raise TimeoutError("Accessibility setup action exceeded remaining run deadline")
                step_timeout_ms = (
                    max(1, round(step_rem_s * 1000.0))
                    if step_rem_s is not None
                    else effective_timeout_ms
                )
                execute_web_action(
                    page=page,
                    step=step,
                    default_timeout_ms=step_timeout_ms,
                    artifacts_dir=target_dir,
                    slug=case_slug,
                    span_id=span_id,
                    step_idx=step_idx,
                    console_errors=console_errors,
                    page_errors=page_errors,
                    evidence_out=evidence_refs,
                )
            if target.wait_for_selector:
                page.locator(target.wait_for_selector).wait_for(
                    state="visible",
                    timeout=effective_timeout_ms,
                )

            audit_report = audit_playwright_page(
                page,
                axe_script_path=opts.axe_script_path,
                axe_tags=opts.axe_tags,
                include_selectors=target.include_selectors,
                exclude_selectors=target.exclude_selectors,
                thresholds=opts.thresholds,
                rtl=profile.rtl,
                min_touch_target_px=profile.min_touch_target_px,
            )

            report_path = target_dir / "accessibility-audit.json"
            report_path.write_text(
                json.dumps(redact_secrets(audit_report), indent=2, default=str),
                encoding="utf-8",
            )
            evidence_refs.append(
                EvidenceRef(
                    kind=EvidenceKind.ACCESSIBILITY_TREE,
                    path=str(report_path),
                    media_type="application/json",
                    sha256=compute_file_sha256(report_path),
                    description=f"In-session accessibility & geometry report for {target.name}",
                )
            )

            geom_issues = list((audit_report.get("geometry") or {}).get("issues") or [])
            blocking_axe, blocking_geom = filter_blocking_findings(audit_report, opts.thresholds)
            metrics = {
                "a11y_violations": float(len(audit_report.get("violations") or [])),
                "a11y_blocking_violations": float(len(blocking_axe)),
                "a11y_passes": float(len(audit_report.get("passes") or [])),
                "geometry_issues": float(len(geom_issues)),
                "overlap_issues": float(
                    sum(
                        1
                        for g in geom_issues
                        if isinstance(g, dict) and g.get("check") == "overlap"
                    )
                ),
                "clipping_issues": float(
                    sum(
                        1
                        for g in geom_issues
                        if isinstance(g, dict) and g.get("check") == "clipping"
                    )
                ),
                "touch_target_issues": float(
                    sum(
                        1
                        for g in geom_issues
                        if isinstance(g, dict) and g.get("check") == "touch_target"
                    )
                ),
                "rtl_issues": float(
                    sum(1 for g in geom_issues if isinstance(g, dict) and g.get("check") == "rtl")
                ),
            }

            if blocking_axe or blocking_geom:
                status = EventStatus.FAILED
                parts: list[str] = []
                if blocking_axe:
                    rule_ids = ", ".join(str(v.get("id")) for v in blocking_axe[:5])
                    parts.append(f"{len(blocking_axe)} blocking WCAG violation(s) [{rule_ids}]")
                if blocking_geom:
                    checks = ", ".join(sorted({str(g.get("check")) for g in blocking_geom}))
                    parts.append(f"{len(blocking_geom)} geometry issue(s) [{checks}]")
                error_obj = ExecutionError(
                    error_type="AccessibilityAuditError",
                    message=f"{target.name} ({profile.name}): " + "; ".join(parts),
                    details={
                        "blocking_violations": blocking_axe[:10],
                        "blocking_geometry": blocking_geom[:10],
                    },
                )
        except (TimeoutError, InterruptedError):
            raise
        except Exception as exc:
            rem_left = context.remaining_timeout()
            if context.cancel_event.is_set() or (
                isinstance(exc, PlaywrightTimeoutError) and rem_left is not None and rem_left <= 0.0
            ):
                context.check_cancelled()
                raise TimeoutError(redact_text(str(exc))) from exc
            status = EventStatus.FAILED
            error_obj = ExecutionError(
                error_type=type(exc).__name__,
                message=redact_text(str(exc)) or f"Accessibility audit failed for '{target.name}'",
            )
        finally:
            ended_at = datetime.now(UTC)
            failed = status != EventStatus.PASSED
            if opts.capture_screenshot == "always" or (
                opts.capture_screenshot == "on_failure" and failed
            ):
                try:
                    shot_path = target_dir / "audit-page.png"
                    page.screenshot(path=str(shot_path), full_page=True)
                    evidence_refs.append(
                        EvidenceRef(
                            kind=EvidenceKind.SCREENSHOT,
                            path=str(shot_path),
                            media_type="image/png",
                            sha256=compute_file_sha256(shot_path),
                            description=f"Accessibility audit screenshot ({profile.name})",
                        )
                    )
                except Exception:
                    pass

        test_case = (
            f"{target.name} [{profile.name}]"
            if len(opts.device_profiles) > 1 or profile.name != "desktop_default"
            else target.name
        )
        return EventSchemaV1(
            run_id=request.run_id,
            trace_id=request.trace_id,
            span_id=span_id,
            parent_span_id=root_span,
            engine_name="accessibility",
            layer=LayerType.ACCESSIBILITY,
            suite_name=request.suite_name,
            test_case=test_case,
            status=status,
            started_at=started_at,
            ended_at=ended_at,
            environment=request.environment,
            device_info=profile.to_device_info(),
            metrics=metrics,
            evidence=evidence_refs,
            error=error_obj,
            tags=target.tags or ["accessibility", "wcag", profile.name],
            metadata={
                "mode": "playwright_axe",
                "scanner": audit_report.get("scanner", "qamesh-builtin-wcag"),
                "url": resolved_url,
                "profile_name": profile.name,
                "traceparent": traceparent,
                **(
                    {"correlated_traceparents": sorted(correlated_traceparents)}
                    if correlated_traceparents
                    else {}
                ),
            },
        )

    def teardown(self, context: EngineContext) -> None:
        with self._setup_lock:
            self._setup_depth = max(0, self._setup_depth - 1)
        context.shared_state["accessibility_teardown_ran"] = True


class AccessibilityEnginePlugin:
    """Built-in pluggy plugin exposing AccessibilityEngineAdapter."""

    @hookimpl
    def qamesh_register_engines(self) -> list[EngineAdapter]:
        return [AccessibilityEngineAdapter()]
