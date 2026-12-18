"""Playwright web engine adapter (native Python, pytest, and TypeScript suite bridge)."""

from __future__ import annotations

import importlib.util
import json
import re
import threading
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from qamesh.core.config.loader import redact_secrets, redact_text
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
    extract_traceparent,
    format_traceparent,
    format_tracestate,
    should_propagate_trace,
)
from qamesh.core.execution.context import compute_file_sha256
from qamesh.core.execution.locks import hold_session_lock
from qamesh.core.plugins.hookspecs import hookimpl
from qamesh.engines._pytest_bridge import run_pytest_suite
from qamesh.engines.playwright.models import (
    PlaywrightEngineOptions,
    WebActionSpec,
    WebScenarioSpec,
)
from qamesh.engines.playwright.ts_bridge import run_playwright_ts_bridge

_TS_CONFIG_FILENAMES: tuple[str, ...] = (
    "playwright.config.ts",
    "playwright.config.js",
    "playwright.config.mts",
    "playwright.config.mjs",
    "playwright.config.cts",
    "playwright.config.cjs",
)


def _safe_slug(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]+", "_", name).strip("_")[:80] or "scenario"


def _read_playwright_headers(obj: Any) -> dict[str, str]:
    all_headers_fn = getattr(obj, "all_headers", None)
    if callable(all_headers_fn):
        try:
            raw = all_headers_fn()
            if isinstance(raw, dict):
                return {str(k): str(v) for k, v in raw.items()}
        except Exception:
            pass
    raw_headers = getattr(obj, "headers", None)
    if isinstance(raw_headers, dict):
        return {str(k): str(v) for k, v in raw_headers.items()}
    return {}


class PlaywrightEngineAdapter:
    """Multi-mode Playwright adapter for native Python, pytest, and JS/TS test suites."""

    def __init__(self) -> None:
        self._setup_lock = threading.Lock()
        self._setup_depth = 0

    @property
    def metadata(self) -> EngineMetadata:
        return EngineMetadata(
            name="playwright",
            version="0.1.0",
            layer=LayerType.WEB,
            description=(
                "Playwright web engine supporting native Python scenarios, pytest suites, "
                "TypeScript runner bridge, W3C traceparent injection, and screenshot/trace capture."
            ),
            capabilities=frozenset(
                {
                    EngineCapability.EXECUTE,
                    EngineCapability.DISCOVER,
                    EngineCapability.TRACING,
                    EngineCapability.SCREENSHOTS,
                }
            ),
        )

    def validate_config(self, config: dict[str, Any]) -> None:
        PlaywrightEngineOptions.model_validate(config)

    def setup(self, context: EngineContext) -> None:
        with self._setup_lock:
            self._setup_depth += 1
        context.shared_state["playwright_setup_ran"] = True

    def execute(self, request: ExecutionRequest, context: EngineContext) -> EngineResult:
        with self._setup_lock:
            if self._setup_depth <= 0:
                raise RuntimeError("PlaywrightEngineAdapter.execute called before setup()")

        opts = PlaywrightEngineOptions.model_validate(request.options)
        resolved_mode = self._resolve_mode(opts)

        lock_resource: str | None = None
        if opts.session_id:
            lock_resource = f"playwright:{opts.browser}:{opts.session_id}"
        elif opts.storage_state_path:
            lock_resource = f"playwright:storage:{Path(opts.storage_state_path).resolve()}"
        elif resolved_mode == "ts_bridge" and opts.ts_project_dir:
            lock_resource = f"playwright:ts:{Path(opts.ts_project_dir).resolve()}"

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
            if resolved_mode == "ts_bridge":
                return run_playwright_ts_bridge(opts, request, context)

            if resolved_mode == "pytest":
                if importlib.util.find_spec("pytest") is None:
                    raise RuntimeError(
                        "pytest is not installed. Install with: pip install 'qamesh[api]'"
                    )
                if importlib.util.find_spec("playwright") is None:
                    raise RuntimeError(
                        "Playwright Python package is not installed. "
                        "Install with: pip install 'qamesh[web]'"
                    )
                pytest_paths = opts.pytest_paths or self._discover_default_pytest_paths()
                extra_env: dict[str, str] = {
                    "QAMESH_PLAYWRIGHT_BROWSER": opts.browser,
                    "QAMESH_PLAYWRIGHT_HEADLESS": "1" if opts.headless else "0",
                    "QAMESH_PLAYWRIGHT_TRACE": opts.capture_trace,
                    "QAMESH_PLAYWRIGHT_SCREENSHOT": opts.capture_screenshot,
                }
                if opts.executable_path:
                    extra_env["QAMESH_PLAYWRIGHT_EXECUTABLE"] = opts.executable_path
                if opts.channel:
                    extra_env["QAMESH_PLAYWRIGHT_CHANNEL"] = opts.channel
                if opts.trace_propagate_origins:
                    extra_env["QAMESH_TRACE_PROPAGATE_ORIGINS"] = ",".join(
                        opts.trace_propagate_origins
                    )
                if opts.trace_propagate_all:
                    extra_env["QAMESH_TRACE_PROPAGATE_ALL"] = "1"
                return run_pytest_suite(
                    engine_name=self.metadata.name,
                    layer=self.metadata.layer,
                    request=request,
                    context=context,
                    pytest_paths=pytest_paths,
                    pytest_args=opts.pytest_args,
                    base_url=opts.base_url,
                    auto_inject_traceparent=opts.propagate_traceparent,
                    extra_env=extra_env,
                    extra_tags=["web", "playwright"],
                )

            if importlib.util.find_spec("playwright") is None:
                raise RuntimeError(
                    "Playwright Python package is not installed. "
                    "Install with: pip install 'qamesh[web]'"
                )
            return self._execute_native_scenarios(opts, request, context)

    def teardown(self, context: EngineContext) -> None:
        with self._setup_lock:
            self._setup_depth = max(0, self._setup_depth - 1)
        context.shared_state["playwright_teardown_ran"] = True

    @staticmethod
    def _discover_default_pytest_paths() -> list[str]:
        for candidate in ("tests/e2e", "tests/web"):
            if Path(candidate).is_dir():
                return [candidate]
        return ["tests/e2e"]

    @staticmethod
    def _resolve_mode(opts: PlaywrightEngineOptions) -> str:
        if opts.mode != "auto":
            return opts.mode
        if opts.scenarios or opts.base_url:
            return "native"
        if opts.ts_project_dir or opts.playwright_config or opts.ts_command:
            return "ts_bridge"
        if opts.pytest_paths:
            return "pytest"
        for filename in _TS_CONFIG_FILENAMES:
            if Path(filename).is_file():
                return "ts_bridge"
        for candidate in ("tests/e2e", "tests/web"):
            if Path(candidate).is_dir():
                return "pytest"
        raise ValueError(
            "PlaywrightEngineAdapter requires 'scenarios', 'base_url', 'pytest_paths', "
            "'ts_project_dir', or 'playwright_config' in options."
        )

    def _execute_native_scenarios(
        self,
        opts: PlaywrightEngineOptions,
        request: ExecutionRequest,
        context: EngineContext,
    ) -> EngineResult:
        from playwright.sync_api import sync_playwright

        scenarios = list(opts.scenarios)
        if not scenarios and opts.base_url:
            scenarios = [
                WebScenarioSpec(
                    name="smoke_base_url",
                    url=opts.base_url,
                    actions=[WebActionSpec(action="goto", url=opts.base_url)],
                    tags=["smoke"],
                )
            ]

        if not scenarios:
            raise ValueError(
                "Playwright native mode requires at least one entry in 'scenarios' or 'base_url'."
            )

        if request.test_filters:
            filters = [flt.lower() for flt in request.test_filters]
            scenarios = [sc for sc in scenarios if any(flt in sc.name.lower() for flt in filters)]

        root_span = new_span_id()
        if not scenarios:
            skipped = EventSchemaV1(
                run_id=request.run_id,
                trace_id=request.trace_id,
                span_id=new_span_id(),
                parent_span_id=root_span,
                engine_name=self.metadata.name,
                layer=self.metadata.layer,
                suite_name=request.suite_name,
                test_case="playwright::filtered_empty",
                status=EventStatus.SKIPPED,
                environment=request.environment,
                tags=["playwright", "web", "native"],
                metadata={"mode": "native", "reason": "no scenarios matched test_filters"},
            )
            context.emit(skipped)
            return EngineResult(
                engine_name=self.metadata.name,
                status=RunStatus.PASSED,
                events=[skipped],
                exit_code=0,
                summary={"mode": "native", "executed": 0, "skipped": 1},
            )

        events: list[EventSchemaV1] = []
        launch_kwargs: dict[str, Any] = {"headless": opts.headless}
        if opts.channel:
            launch_kwargs["channel"] = opts.channel
        if opts.executable_path:
            launch_kwargs["executable_path"] = opts.executable_path

        pw = sync_playwright().start()
        browser = None
        try:
            browser_type = getattr(pw, opts.browser)
            browser = browser_type.launch(**launch_kwargs)
            for scenario in scenarios:
                context.check_cancelled()
                ev = self._run_native_scenario(
                    browser=browser,
                    scenario=scenario,
                    opts=opts,
                    request=request,
                    context=context,
                    root_span=root_span,
                )
                context.emit(ev)
                events.append(ev)
        finally:
            if browser is not None:
                browser.close()
            pw.stop()

        if any(ev.status == EventStatus.ERROR for ev in events):
            run_status = RunStatus.ERROR
            exit_code = 2
        elif any(ev.status == EventStatus.FAILED for ev in events):
            run_status = RunStatus.FAILED
            exit_code = 1
        else:
            run_status = RunStatus.PASSED
            exit_code = 0

        return EngineResult(
            engine_name=self.metadata.name,
            status=run_status,
            events=events,
            exit_code=exit_code,
            summary={"mode": "native", "browser": opts.browser, "executed": len(events)},
        )

    def _run_native_scenario(
        self,
        *,
        browser: Any,
        scenario: WebScenarioSpec,
        opts: PlaywrightEngineOptions,
        request: ExecutionRequest,
        context: EngineContext,
        root_span: str,
    ) -> EventSchemaV1:
        span_id = new_span_id()
        traceparent = (
            format_traceparent(request.trace_id, span_id) if opts.propagate_traceparent else None
        )
        tracestate = format_tracestate(request.run_id)
        slug = _safe_slug(scenario.name)
        started_at = datetime.now(UTC)

        allowed_origins: set[str] = {
            origin
            for item in opts.trace_propagate_origins
            if (origin := extract_origin(item)) is not None
        }
        for candidate_url in [
            opts.base_url,
            scenario.url,
            *(act.url for act in scenario.actions if act.url),
        ]:
            if (origin := extract_origin(candidate_url)) is not None:
                allowed_origins.add(origin)

        ctx_kwargs: dict[str, Any] = {}
        if opts.base_url:
            ctx_kwargs["base_url"] = opts.base_url
        if opts.storage_state_path:
            ctx_kwargs["storage_state"] = opts.storage_state_path
        if scenario.viewport is not None:
            ctx_kwargs["viewport"] = {
                "width": scenario.viewport.width,
                "height": scenario.viewport.height,
            }

        rem_s = context.remaining_timeout(opts.timeout_ms / 1000.0)
        effective_timeout_ms = (
            max(100, round(rem_s * 1000.0)) if rem_s is not None else opts.timeout_ms
        )

        browser_context = browser.new_context(**ctx_kwargs)
        browser_context.set_default_timeout(effective_timeout_ms)

        console_logs: list[str] = []
        console_errors: list[str] = []
        page_errors: list[str] = []
        network_records: list[dict[str, Any]] = []
        explicit_evidence: list[EvidenceRef] = []

        if opts.propagate_traceparent:

            def _route_handler(route: Any, pw_request: Any) -> None:
                if should_propagate_trace(
                    pw_request.url,
                    allowed_origins,
                    opts.trace_propagate_all,
                ):
                    headers = dict(pw_request.headers)
                    lower_keys = {k.lower() for k in headers}
                    if TRACEPARENT_HEADER not in lower_keys and traceparent is not None:
                        headers[TRACEPARENT_HEADER] = traceparent
                    if TRACESTATE_HEADER not in lower_keys:
                        headers[TRACESTATE_HEADER] = tracestate
                    route.continue_(headers=headers)
                else:
                    route.continue_()

            browser_context.route("**/*", _route_handler)

        def _on_response(resp: Any) -> None:
            req = resp.request
            req_headers = _read_playwright_headers(req)
            resp_headers = _read_playwright_headers(resp)
            req_tp = extract_traceparent(req_headers)
            resp_tp = extract_traceparent(resp_headers)
            network_records.append(
                {
                    "method": req.method,
                    "url": redact_text(str(req.url)),
                    "resource_type": req.resource_type,
                    "status": resp.status,
                    "request_traceparent": req_tp.traceparent if req_tp is not None else None,
                    "response_traceparent": resp_tp.traceparent if resp_tp is not None else None,
                }
            )

        def _on_request_failed(req: Any) -> None:
            req_headers = _read_playwright_headers(req)
            req_tp = extract_traceparent(req_headers)
            network_records.append(
                {
                    "method": req.method,
                    "url": redact_text(str(req.url)),
                    "resource_type": req.resource_type,
                    "failure": req.failure,
                    "request_traceparent": req_tp.traceparent if req_tp is not None else None,
                }
            )

        browser_context.on("response", _on_response)
        browser_context.on("requestfailed", _on_request_failed)

        tracing_started = False
        if opts.capture_trace != "never":
            browser_context.tracing.start(screenshots=True, snapshots=True, sources=True)
            tracing_started = True

        page = browser_context.new_page()

        def _on_console(msg: Any) -> None:
            line = f"[{msg.type}] {msg.text}"
            console_logs.append(line)
            if msg.type == "error":
                console_errors.append(msg.text)

        def _on_page_error(exc: Any) -> None:
            msg = str(exc)
            console_logs.append(f"[pageerror] {msg}")
            page_errors.append(msg)

        page.on("console", _on_console)
        page.on("pageerror", _on_page_error)

        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

        actions_executed = 0
        status = EventStatus.PASSED
        error_obj: ExecutionError | None = None
        extra_metrics: dict[str, float] = {}

        try:
            actions_to_run = list(scenario.actions)
            if scenario.url and (not actions_to_run or actions_to_run[0].action != "goto"):
                actions_to_run.insert(0, WebActionSpec(action="goto", url=scenario.url))
            elif not actions_to_run and opts.base_url:
                actions_to_run.append(WebActionSpec(action="goto", url=opts.base_url))

            for step_idx, step in enumerate(actions_to_run, start=1):
                context.check_cancelled()
                step_rem_s = context.remaining_timeout(opts.timeout_ms / 1000.0)
                if step_rem_s is not None and step_rem_s <= 0.0:
                    raise TimeoutError("Playwright scenario exceeded remaining run deadline")
                step_timeout_ms = (
                    max(1, round(step_rem_s * 1000.0))
                    if step_rem_s is not None
                    else opts.timeout_ms
                )
                page.set_default_timeout(step_timeout_ms)
                execute_web_action(
                    page=page,
                    step=step,
                    default_timeout_ms=step_timeout_ms,
                    artifacts_dir=context.artifacts_dir,
                    slug=slug,
                    span_id=span_id,
                    step_idx=step_idx,
                    console_errors=console_errors,
                    page_errors=page_errors,
                    evidence_out=explicit_evidence,
                )
                actions_executed += 1

            if scenario.audit_accessibility:
                from qamesh.engines.accessibility.models import A11yRuleThresholds
                from qamesh.engines.accessibility.scanner import (
                    audit_playwright_page,
                    filter_blocking_findings,
                )

                thresholds = A11yRuleThresholds()
                audit = audit_playwright_page(page, thresholds=thresholds)
                a11y_path = context.artifacts_dir / f"{slug}_{span_id}_accessibility.json"
                a11y_path.write_text(
                    json.dumps(redact_secrets(audit), indent=2, default=str),
                    encoding="utf-8",
                )
                explicit_evidence.append(
                    EvidenceRef(
                        kind=EvidenceKind.ACCESSIBILITY_TREE,
                        path=str(a11y_path),
                        media_type="application/json",
                        sha256=compute_file_sha256(a11y_path),
                        description=f"In-session accessibility audit for {scenario.name}",
                    )
                )
                blocking_axe, blocking_geom = filter_blocking_findings(audit, thresholds)
                geom_issues = list((audit.get("geometry") or {}).get("issues") or [])
                extra_metrics["a11y_violations"] = float(len(audit.get("violations") or []))
                extra_metrics["geometry_issues"] = float(len(geom_issues))
                if blocking_axe or blocking_geom:
                    raise AssertionError(
                        f"In-session accessibility check failed ({len(blocking_axe)} WCAG, "
                        f"{len(blocking_geom)} geometry)"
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
                message=redact_text(str(exc)) or f"Playwright scenario '{scenario.name}' failed",
            )
        finally:
            ended_at = datetime.now(UTC)
            failed = status != EventStatus.PASSED

            if opts.capture_screenshot == "always" or (
                opts.capture_screenshot == "on_failure" and failed
            ):
                shot_path = context.artifacts_dir / f"{slug}_{span_id}.png"
                try:
                    page.screenshot(path=str(shot_path), full_page=True)
                    if shot_path.is_file():
                        explicit_evidence.append(
                            EvidenceRef(
                                kind=EvidenceKind.SCREENSHOT,
                                path=str(shot_path),
                                media_type="image/png",
                                sha256=compute_file_sha256(shot_path),
                                description=f"Playwright screenshot for {scenario.name}",
                            )
                        )
                except Exception:
                    pass

            if tracing_started:
                save_trace = opts.capture_trace == "always" or (
                    opts.capture_trace == "on_failure" and failed
                )
                if save_trace:
                    trace_path = context.artifacts_dir / f"{slug}_{span_id}_trace.zip"
                    try:
                        browser_context.tracing.stop(path=str(trace_path))
                        if trace_path.is_file():
                            explicit_evidence.append(
                                EvidenceRef(
                                    kind=EvidenceKind.TRACE,
                                    path=str(trace_path),
                                    media_type="application/zip",
                                    sha256=compute_file_sha256(trace_path),
                                    description=f"Playwright trace archive for {scenario.name}",
                                )
                            )
                    except Exception:
                        pass
                else:
                    with suppress(Exception):
                        browser_context.tracing.stop()

            if opts.capture_console_logs and console_logs:
                log_path = context.artifacts_dir / f"{slug}_{span_id}_console.log"
                log_path.write_text(
                    "\n".join(redact_text(line) for line in console_logs),
                    encoding="utf-8",
                )
                explicit_evidence.append(
                    EvidenceRef(
                        kind=EvidenceKind.LOG,
                        path=str(log_path),
                        media_type="text/plain",
                        sha256=compute_file_sha256(log_path),
                        description=f"Browser console and pageerror log for {scenario.name}",
                    )
                )

            if opts.capture_network_evidence and network_records:
                net_path = context.artifacts_dir / f"{slug}_{span_id}_network.json"
                redacted_payload = redact_secrets(
                    {
                        "run_id": request.run_id,
                        "trace_id": request.trace_id,
                        "span_id": span_id,
                        "traceparent": traceparent,
                        "scenario": scenario.name,
                        "requests": network_records,
                    }
                )
                net_path.write_text(
                    json.dumps(redacted_payload, indent=2),
                    encoding="utf-8",
                )
                explicit_evidence.append(
                    EvidenceRef(
                        kind=EvidenceKind.NETWORK,
                        path=str(net_path),
                        media_type="application/json",
                        sha256=compute_file_sha256(net_path),
                        description=f"Browser network and trace headers for {scenario.name}",
                    )
                )

            browser_context.close()

        correlated_traceparents = sorted(
            {str(val) for rec in network_records if (val := rec.get("response_traceparent"))}
        )
        failed_requests = sum(
            1
            for rec in network_records
            if rec.get("failure") or (isinstance(rec.get("status"), int) and rec["status"] >= 400)
        )
        metadata: dict[str, Any] = {
            "mode": "native",
            "browser": opts.browser,
            "traceparent": traceparent,
        }
        if correlated_traceparents:
            metadata["correlated_traceparents"] = correlated_traceparents

        return EventSchemaV1(
            run_id=request.run_id,
            trace_id=request.trace_id,
            span_id=span_id,
            parent_span_id=root_span,
            engine_name=self.metadata.name,
            layer=self.metadata.layer,
            suite_name=request.suite_name,
            test_case=scenario.name,
            status=status,
            started_at=started_at,
            ended_at=ended_at,
            environment=request.environment,
            device_info={"browser": opts.browser, "headless": opts.headless},
            metrics={
                "actions_executed": float(actions_executed),
                "network_requests": float(len(network_records)),
                "failed_requests": float(failed_requests),
                "console_errors": float(len(console_errors)),
                "page_errors": float(len(page_errors)),
                **extra_metrics,
            },
            evidence=explicit_evidence,
            error=error_obj,
            tags=sorted({"playwright", "web", "native", opts.browser, *scenario.tags}),
            metadata=metadata,
        )

    @staticmethod
    def _execute_action(
        *,
        page: Any,
        step: WebActionSpec,
        default_timeout_ms: int,
        artifacts_dir: Path,
        slug: str,
        span_id: str,
        step_idx: int,
        console_errors: list[str],
        page_errors: list[str],
        evidence_out: list[EvidenceRef],
    ) -> None:
        execute_web_action(
            page=page,
            step=step,
            default_timeout_ms=default_timeout_ms,
            artifacts_dir=artifacts_dir,
            slug=slug,
            span_id=span_id,
            step_idx=step_idx,
            console_errors=console_errors,
            page_errors=page_errors,
            evidence_out=evidence_out,
        )


def execute_web_action(
    *,
    page: Any,
    step: WebActionSpec,
    default_timeout_ms: int,
    artifacts_dir: Path,
    slug: str,
    span_id: str,
    step_idx: int,
    console_errors: list[str],
    page_errors: list[str],
    evidence_out: list[EvidenceRef],
) -> None:
    """Execute one declarative WebActionSpec step on a live Playwright Page."""
    from playwright.sync_api import expect

    timeout = step.timeout_ms if step.timeout_ms is not None else default_timeout_ms

    if step.action == "goto":
        assert step.url is not None
        page.goto(step.url, wait_until=step.wait_until, timeout=timeout)
    elif step.action == "click":
        assert step.selector is not None
        page.locator(step.selector).click(timeout=timeout)
    elif step.action == "fill":
        assert step.selector is not None and step.value is not None
        page.locator(step.selector).fill(step.value, timeout=timeout)
    elif step.action == "press":
        assert step.selector is not None and step.key is not None
        page.locator(step.selector).press(step.key, timeout=timeout)
    elif step.action == "select":
        assert step.selector is not None and step.value is not None
        page.locator(step.selector).select_option(step.value, timeout=timeout)
    elif step.action == "check":
        assert step.selector is not None
        page.locator(step.selector).check(timeout=timeout)
    elif step.action == "uncheck":
        assert step.selector is not None
        page.locator(step.selector).uncheck(timeout=timeout)
    elif step.action == "wait_for_selector":
        assert step.selector is not None
        page.locator(step.selector).wait_for(state=step.state, timeout=timeout)
    elif step.action == "wait_for_url":
        target = step.pattern or step.url
        assert target is not None
        page.wait_for_url(target, timeout=timeout)
    elif step.action == "assert_visible":
        assert step.selector is not None
        expect(page.locator(step.selector)).to_be_visible(timeout=timeout)
    elif step.action == "assert_hidden":
        assert step.selector is not None
        expect(page.locator(step.selector)).to_be_hidden(timeout=timeout)
    elif step.action == "assert_text":
        assert step.selector is not None and step.text is not None
        locator = page.locator(step.selector)
        if step.exact:
            expect(locator).to_have_text(step.text, timeout=timeout)
        else:
            expect(locator).to_contain_text(step.text, timeout=timeout)
    elif step.action == "assert_title_contains":
        assert step.text is not None
        expect(page).to_have_title(re.compile(re.escape(step.text)), timeout=timeout)
    elif step.action == "assert_url_contains":
        assert step.text is not None
        expect(page).to_have_url(re.compile(re.escape(step.text)), timeout=timeout)
    elif step.action == "assert_no_console_errors":
        if console_errors or page_errors:
            combined = [*console_errors, *page_errors]
            raise AssertionError(f"Browser console/page errors detected: {combined}")
    elif step.action == "screenshot":
        shot_label = _safe_slug(step.name or f"step_{step_idx}")
        shot_path = artifacts_dir / f"{slug}_{span_id}_{shot_label}.png"
        page.screenshot(path=str(shot_path), full_page=step.full_page)
        evidence_out.append(
            EvidenceRef(
                kind=EvidenceKind.SCREENSHOT,
                path=str(shot_path),
                media_type="image/png",
                sha256=compute_file_sha256(shot_path),
                description=f"Step screenshot '{shot_label}'",
            )
        )


class PlaywrightEnginePlugin:
    """pluggy plugin exposing PlaywrightEngineAdapter via qamesh.engines entry point."""

    @hookimpl
    def qamesh_register_engines(self) -> list[EngineAdapter]:
        return [PlaywrightEngineAdapter()]
