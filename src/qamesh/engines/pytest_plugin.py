"""QAMesh pytest plugin providing W3C traceparent fixtures and execution reporting."""

from __future__ import annotations

import contextvars
import functools
import hashlib
import json
import os
import re
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from qamesh.core.config.loader import redact_secrets, redact_text
from qamesh.core.events.schema_v1 import (
    EvidenceKind,
    new_span_id,
    new_trace_id,
)
from qamesh.core.events.trace import (
    TRACEPARENT_HEADER,
    TRACESTATE_HEADER,
    extract_origin,
    extract_traceparent,
    format_traceparent,
    format_tracestate,
    merge_tracestate,
    should_propagate_trace,
)

if TYPE_CHECKING:
    import httpx
    from playwright.sync_api import BrowserContext, Page


@dataclass(slots=True)
class _ActiveTestState:
    nodeid: str
    span_id: str
    trace_id: str
    traceparent: str
    tracestate: str
    started_at: datetime
    ended_at: datetime | None = None
    status: str = "passed"
    duration_seconds: float = 0.0
    error_type: str | None = None
    error_message: str | None = None
    stack_trace: str | None = None
    tags: list[str] = field(default_factory=list)
    network_calls: list[dict[str, Any]] = field(default_factory=list)
    evidence: list[dict[str, Any]] = field(default_factory=list)
    stdout: str = ""
    stderr: str = ""
    _prev_traceparent_env: str | None = None
    _prev_tracestate_env: str | None = None


_ACTIVE_STATE: contextvars.ContextVar[_ActiveTestState | None] = contextvars.ContextVar(
    "qamesh_active_test_state",
    default=None,
)
_STATE_STASH_KEY: pytest.StashKey[_ActiveTestState] = pytest.StashKey()


def _safe_slug(text: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]+", "_", text).strip("_")[:80] or "test"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


class _QAMeshPytestRecorder:
    """Session-scoped state coordinating pytest hooks and httpx instrumentation."""

    def __init__(self) -> None:
        self.report_path: Path | None = (
            Path(raw) if (raw := os.environ.get("QAMESH_REPORT_PATH")) else None
        )
        self.run_id: str = os.environ.get("QAMESH_RUN_ID") or "pytest-run"
        raw_trace = os.environ.get("QAMESH_TRACE_ID") or ""
        self.trace_id: str = raw_trace if len(raw_trace) == 32 else new_trace_id()
        self.parent_span_id: str | None = os.environ.get("QAMESH_PARENT_SPAN_ID") or None
        self.artifacts_dir: Path = Path(
            os.environ.get("QAMESH_ARTIFACTS_DIR") or ".qamesh/artifacts/pytest"
        )
        self.base_url: str | None = os.environ.get("QAMESH_BASE_URL") or None
        self.auto_traceparent: bool = os.environ.get("QAMESH_AUTO_TRACEPARENT", "1") != "0"
        self.propagate_all: bool = os.environ.get("QAMESH_TRACE_PROPAGATE_ALL", "0") == "1"
        raw_origins = os.environ.get("QAMESH_TRACE_PROPAGATE_ORIGINS", "")
        self.trace_origins: set[str] = {
            origin
            for item in [self.base_url, *(x.strip() for x in raw_origins.split(",") if x.strip())]
            if (origin := extract_origin(item)) is not None
        }
        self.tests: list[dict[str, Any]] = []
        self.session_errors: list[dict[str, Any]] = []
        self._orig_sync_send: Any = None
        self._orig_async_send: Any = None
        self._patched_httpx: bool = False

    def install_httpx_hooks(self) -> None:
        if not self.auto_traceparent or self._patched_httpx:
            return
        try:
            import httpx

            from qamesh.engines.api.client import summarize_httpx_exchange
        except ImportError:
            return

        orig_sync = httpx.Client.send
        orig_async = httpx.AsyncClient.send
        self._orig_sync_send = orig_sync
        self._orig_async_send = orig_async

        @functools.wraps(orig_sync)
        def _wrapped_sync_send(
            client_self: httpx.Client,
            request: httpx.Request,
            *args: Any,
            **kwargs: Any,
        ) -> httpx.Response:
            state = _ACTIVE_STATE.get()
            if state is not None:
                allow = not self.trace_origins or should_propagate_trace(
                    str(request.url),
                    self.trace_origins,
                    self.propagate_all,
                )
                if allow:
                    if TRACEPARENT_HEADER not in request.headers:
                        request.headers[TRACEPARENT_HEADER] = state.traceparent
                    if state.tracestate:
                        existing_ts = request.headers.get(TRACESTATE_HEADER)
                        if existing_ts:
                            request.headers[TRACESTATE_HEADER] = merge_tracestate(
                                existing_ts,
                                state.tracestate,
                                overwrite_vendor=False,
                            )
                        else:
                            request.headers[TRACESTATE_HEADER] = state.tracestate

            started = time.perf_counter()
            try:
                response = orig_sync(client_self, request, *args, **kwargs)
            except Exception as exc:
                if state is not None:
                    elapsed_ms = (time.perf_counter() - started) * 1000.0
                    req_trace = extract_traceparent(request.headers)
                    state.network_calls.append(
                        {
                            "method": request.method,
                            "url": str(request.url),
                            "request_traceparent": req_trace.traceparent if req_trace else None,
                            "elapsed_ms": round(elapsed_ms, 3),
                            "error_type": type(exc).__name__,
                            "error_message": str(exc),
                        }
                    )
                raise

            if state is not None:
                elapsed_ms = (time.perf_counter() - started) * 1000.0
                state.network_calls.append(
                    summarize_httpx_exchange(request, response, elapsed_ms=elapsed_ms)
                )
            return response

        @functools.wraps(orig_async)
        async def _wrapped_async_send(
            client_self: httpx.AsyncClient,
            request: httpx.Request,
            *args: Any,
            **kwargs: Any,
        ) -> httpx.Response:
            state = _ACTIVE_STATE.get()
            if state is not None:
                allow = not self.trace_origins or should_propagate_trace(
                    str(request.url),
                    self.trace_origins,
                    self.propagate_all,
                )
                if allow:
                    if TRACEPARENT_HEADER not in request.headers:
                        request.headers[TRACEPARENT_HEADER] = state.traceparent
                    if state.tracestate:
                        existing_ts = request.headers.get(TRACESTATE_HEADER)
                        if existing_ts:
                            request.headers[TRACESTATE_HEADER] = merge_tracestate(
                                existing_ts,
                                state.tracestate,
                                overwrite_vendor=False,
                            )
                        else:
                            request.headers[TRACESTATE_HEADER] = state.tracestate

            started = time.perf_counter()
            try:
                response = await orig_async(client_self, request, *args, **kwargs)
            except Exception as exc:
                if state is not None:
                    elapsed_ms = (time.perf_counter() - started) * 1000.0
                    req_trace = extract_traceparent(request.headers)
                    state.network_calls.append(
                        {
                            "method": request.method,
                            "url": str(request.url),
                            "request_traceparent": req_trace.traceparent if req_trace else None,
                            "elapsed_ms": round(elapsed_ms, 3),
                            "error_type": type(exc).__name__,
                            "error_message": str(exc),
                        }
                    )
                raise

            if state is not None:
                elapsed_ms = (time.perf_counter() - started) * 1000.0
                state.network_calls.append(
                    summarize_httpx_exchange(request, response, elapsed_ms=elapsed_ms)
                )
            return response

        httpx.Client.send = _wrapped_sync_send  # type: ignore[method-assign]
        httpx.AsyncClient.send = _wrapped_async_send  # type: ignore[method-assign]
        self._patched_httpx = True

    def uninstall_httpx_hooks(self) -> None:
        if not self._patched_httpx:
            return
        try:
            import httpx

            if self._orig_sync_send is not None:
                httpx.Client.send = self._orig_sync_send  # type: ignore[method-assign]
            if self._orig_async_send is not None:
                httpx.AsyncClient.send = self._orig_async_send  # type: ignore[method-assign]
        except ImportError:
            pass
        self._patched_httpx = False


_RECORDER_KEY: pytest.StashKey[_QAMeshPytestRecorder] = pytest.StashKey()


def _get_recorder(session: pytest.Session) -> _QAMeshPytestRecorder:
    recorder = session.stash.get(_RECORDER_KEY, None)
    if recorder is None:
        recorder = _QAMeshPytestRecorder()
        session.stash[_RECORDER_KEY] = recorder
    return recorder


@pytest.hookimpl
def pytest_sessionstart(session: pytest.Session) -> None:
    recorder = _get_recorder(session)
    if recorder.report_path is not None:
        recorder.artifacts_dir.mkdir(parents=True, exist_ok=True)
        recorder.install_httpx_hooks()


@pytest.hookimpl
def pytest_collectreport(report: pytest.CollectReport) -> None:
    if not report.failed:
        return
    # Record collection failures so syntax/import issues are reported as ERROR events.
    session = getattr(report, "session", None)
    if session is None:
        return
    recorder = _get_recorder(session)
    if recorder.report_path is None:
        return
    recorder.session_errors.append(
        {
            "nodeid": report.nodeid or "<collection>",
            "message": str(report.longrepr),
        }
    )


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_logstart(nodeid: str, location: tuple[str, int | None, str]) -> None:
    # State is initialized in pytest_runtest_setup where the item object is available.
    return None


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item: pytest.Item) -> None:
    recorder = _get_recorder(item.session)
    span_id = new_span_id()
    traceparent = format_traceparent(recorder.trace_id, span_id)
    tracestate = format_tracestate(recorder.run_id)
    tags = sorted({mark.name for mark in item.iter_markers()})
    state = _ActiveTestState(
        nodeid=item.nodeid,
        span_id=span_id,
        trace_id=recorder.trace_id,
        traceparent=traceparent,
        tracestate=tracestate,
        started_at=datetime.now(UTC),
        tags=tags,
        _prev_traceparent_env=os.environ.get("TRACEPARENT"),
        _prev_tracestate_env=os.environ.get("TRACESTATE"),
    )
    if recorder.auto_traceparent:
        os.environ["TRACEPARENT"] = traceparent
        os.environ["TRACESTATE"] = merge_tracestate(os.environ.get("TRACESTATE"), tracestate)
    _ACTIVE_STATE.set(state)
    item.stash[_STATE_STASH_KEY] = state


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[Any]) -> Iterator[None]:
    outcome = yield
    report: pytest.TestReport = outcome.get_result()
    state = item.stash.get(_STATE_STASH_KEY, None)
    if state is None:
        return

    state.duration_seconds += float(getattr(report, "duration", 0.0) or 0.0)
    if report.capstdout:
        state.stdout += report.capstdout
    if report.capstderr:
        state.stderr += report.capstderr

    if call.when == "setup":
        if report.failed:
            state.status = "error"
            state.error_type = (
                call.excinfo.typename if call.excinfo is not None else "PytestSetupError"
            )
            state.error_message = (
                str(call.excinfo.value) if call.excinfo is not None else "Fixture setup failed"
            )
            state.stack_trace = report.longreprtext
        elif report.skipped:
            state.status = "skipped"
    elif call.when == "call":
        if report.passed:
            state.status = "passed"
        elif report.skipped:
            state.status = "skipped"
        elif report.failed:
            state.status = "failed"
            state.error_type = (
                call.excinfo.typename if call.excinfo is not None else "AssertionError"
            )
            state.error_message = (
                str(call.excinfo.value) if call.excinfo is not None else "Test failed"
            )
            state.stack_trace = report.longreprtext
    elif call.when == "teardown" and report.failed and state.status == "passed":
        state.status = "error"
        state.error_type = (
            call.excinfo.typename if call.excinfo is not None else "PytestTeardownError"
        )
        state.error_message = (
            str(call.excinfo.value) if call.excinfo is not None else "Fixture teardown failed"
        )
        state.stack_trace = report.longreprtext


@pytest.hookimpl(trylast=True)
def pytest_runtest_teardown(item: pytest.Item) -> None:
    recorder = _get_recorder(item.session)
    state = item.stash.get(_STATE_STASH_KEY, None)
    if state is None:
        return

    state.ended_at = datetime.now(UTC)
    if recorder.report_path is not None and state.network_calls:
        recorder.artifacts_dir.mkdir(parents=True, exist_ok=True)
        net_path = recorder.artifacts_dir / f"{_safe_slug(state.nodeid)}_{state.span_id}_net.json"
        net_path.write_text(
            json.dumps(
                redact_secrets(
                    {
                        "run_id": recorder.run_id,
                        "trace_id": state.trace_id,
                        "span_id": state.span_id,
                        "traceparent": state.traceparent,
                        "nodeid": state.nodeid,
                        "requests": state.network_calls,
                    }
                ),
                indent=2,
                default=str,
            ),
            encoding="utf-8",
        )
        state.evidence.append(
            {
                "kind": EvidenceKind.NETWORK.value,
                "path": str(net_path),
                "media_type": "application/json",
                "sha256": _sha256_file(net_path),
                "description": f"HTTP network trace for {state.nodeid}",
            }
        )

    if state._prev_traceparent_env is None:
        os.environ.pop("TRACEPARENT", None)
    else:
        os.environ["TRACEPARENT"] = state._prev_traceparent_env
    if state._prev_tracestate_env is None:
        os.environ.pop("TRACESTATE", None)
    else:
        os.environ["TRACESTATE"] = state._prev_tracestate_env
    _ACTIVE_STATE.set(None)

    if recorder.report_path is not None:
        correlated_traceparents = sorted(
            {str(val) for call in state.network_calls if (val := call.get("response_traceparent"))}
        )
        latencies = [
            float(call["elapsed_ms"])
            for call in state.network_calls
            if isinstance(call.get("elapsed_ms"), (int, float))
        ]
        failed_http = sum(
            1
            for call in state.network_calls
            if call.get("error_type")
            or (isinstance(call.get("status_code"), int) and int(call["status_code"]) >= 400)
        )
        metrics: dict[str, float] = {
            "duration_ms": round(state.duration_seconds * 1000.0, 3),
        }
        if state.network_calls:
            metrics["http_requests"] = float(len(state.network_calls))
            metrics["http_failures"] = float(failed_http)
            if latencies:
                metrics["avg_http_latency_ms"] = round(sum(latencies) / len(latencies), 3)

        recorder.tests.append(
            {
                "nodeid": state.nodeid,
                "span_id": state.span_id,
                "trace_id": state.trace_id,
                "traceparent": state.traceparent,
                "status": state.status,
                "started_at": state.started_at.isoformat(),
                "ended_at": (state.ended_at or datetime.now(UTC)).isoformat(),
                "duration_ms": round(state.duration_seconds * 1000.0, 3),
                "error_type": state.error_type,
                "error_message": state.error_message,
                "stack_trace": state.stack_trace,
                "tags": state.tags,
                "metrics": metrics,
                "evidence": state.evidence,
                "correlated_traceparents": correlated_traceparents,
            }
        )


@pytest.hookimpl
def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    recorder = _get_recorder(session)
    recorder.uninstall_httpx_hooks()
    if recorder.report_path is None:
        return

    recorder.report_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "run_id": recorder.run_id,
        "trace_id": recorder.trace_id,
        "parent_span_id": recorder.parent_span_id,
        "exitstatus": int(exitstatus),
        "tests": recorder.tests,
        "session_errors": recorder.session_errors,
    }
    recorder.report_path.write_text(
        json.dumps(redact_secrets(payload), indent=2, default=str),
        encoding="utf-8",
    )


@pytest.fixture()
def qamesh_run_id(request: pytest.FixtureRequest) -> str:
    """Return the active QAMesh run ID."""
    return _get_recorder(request.session).run_id


@pytest.fixture()
def qamesh_trace_id(request: pytest.FixtureRequest) -> str:
    """Return the active 32-hex W3C trace ID."""
    state = _ACTIVE_STATE.get()
    if state is not None:
        return state.trace_id
    return _get_recorder(request.session).trace_id


@pytest.fixture()
def qamesh_span_id() -> str:
    """Return the current test item's 16-hex span ID."""
    state = _ACTIVE_STATE.get()
    return state.span_id if state is not None else new_span_id()


@pytest.fixture()
def qamesh_traceparent(qamesh_trace_id: str, qamesh_span_id: str) -> str:
    """Return the W3C `traceparent` header string for the active test."""
    return format_traceparent(qamesh_trace_id, qamesh_span_id)


@pytest.fixture()
def qamesh_trace_headers(
    qamesh_traceparent: str,
    qamesh_run_id: str,
) -> dict[str, str]:
    """Return W3C trace headers (`traceparent` and `tracestate`) for the active test."""
    return {
        TRACEPARENT_HEADER: qamesh_traceparent,
        TRACESTATE_HEADER: format_tracestate(qamesh_run_id),
    }


@pytest.fixture()
def qamesh_base_url(request: pytest.FixtureRequest) -> str | None:
    """Return the configured base URL from QAMesh options, if any."""
    return _get_recorder(request.session).base_url


@pytest.fixture()
def qamesh_artifacts_dir(request: pytest.FixtureRequest) -> Path:
    """Return the per-engine artifacts directory."""
    path = _get_recorder(request.session).artifacts_dir
    path.mkdir(parents=True, exist_ok=True)
    return path


@pytest.fixture()
def qamesh_httpx_client(
    qamesh_trace_id: str,
    qamesh_span_id: str,
    qamesh_run_id: str,
    qamesh_base_url: str | None,
) -> Iterator[httpx.Client]:
    """Yield an httpx.Client injecting W3C traceparent headers automatically."""
    from qamesh.engines.api.client import create_traced_client

    client = create_traced_client(
        trace_id=qamesh_trace_id,
        span_id=qamesh_span_id,
        run_id=qamesh_run_id,
        base_url=qamesh_base_url,
    )
    try:
        yield client
    finally:
        client.close()


@pytest.fixture()
def qamesh_browser_context(
    request: pytest.FixtureRequest,
    qamesh_trace_id: str,
    qamesh_span_id: str,
    qamesh_run_id: str,
    qamesh_base_url: str | None,
    qamesh_artifacts_dir: Path,
) -> Iterator[BrowserContext]:
    """Yield a Playwright BrowserContext wired with traceparent, trace zip, and logs."""
    from playwright.sync_api import sync_playwright

    browser_name = os.environ.get("QAMESH_PLAYWRIGHT_BROWSER", "chromium")
    headless = os.environ.get("QAMESH_PLAYWRIGHT_HEADLESS", "1") != "0"
    trace_mode = os.environ.get("QAMESH_PLAYWRIGHT_TRACE", "always")
    screenshot_mode = os.environ.get("QAMESH_PLAYWRIGHT_SCREENSHOT", "always")
    executable_path = os.environ.get("QAMESH_PLAYWRIGHT_EXECUTABLE") or None
    channel = os.environ.get("QAMESH_PLAYWRIGHT_CHANNEL") or None

    traceparent = format_traceparent(qamesh_trace_id, qamesh_span_id)
    tracestate = format_tracestate(qamesh_run_id)
    state = _ACTIVE_STATE.get()
    slug = _safe_slug(request.node.nodeid)

    pw = sync_playwright().start()
    browser_type = getattr(pw, browser_name)
    launch_kwargs: dict[str, Any] = {"headless": headless}
    if executable_path:
        launch_kwargs["executable_path"] = executable_path
    if channel:
        launch_kwargs["channel"] = channel

    browser = browser_type.launch(**launch_kwargs)
    context_kwargs: dict[str, Any] = {}
    if qamesh_base_url:
        context_kwargs["base_url"] = qamesh_base_url
    context = browser.new_context(**context_kwargs)

    recorder = _get_recorder(request.session)
    allowed_origins: set[str] = set(recorder.trace_origins)
    if qamesh_base_url and (origin := extract_origin(qamesh_base_url)) is not None:
        allowed_origins.add(origin)

    if recorder.auto_traceparent:

        def _route_handler(route: Any, pw_req: Any) -> None:
            if (
                not allowed_origins
                and not recorder.propagate_all
                and getattr(pw_req, "resource_type", "") == "document"
                and (first_origin := extract_origin(pw_req.url)) is not None
            ):
                allowed_origins.add(first_origin)

            if should_propagate_trace(pw_req.url, allowed_origins, recorder.propagate_all):
                headers = dict(pw_req.headers)
                lower_keys = {k.lower() for k in headers}
                if TRACEPARENT_HEADER not in lower_keys:
                    headers[TRACEPARENT_HEADER] = traceparent
                existing_ts_key = next(
                    (k for k in headers if k.lower() == TRACESTATE_HEADER),
                    None,
                )
                if existing_ts_key is not None:
                    headers[existing_ts_key] = merge_tracestate(
                        headers[existing_ts_key],
                        tracestate,
                        overwrite_vendor=False,
                    )
                else:
                    headers[TRACESTATE_HEADER] = tracestate
                route.continue_(headers=headers)
            else:
                route.continue_()

        context.route("**/*", _route_handler)

    console_entries: list[str] = []
    network_entries: list[dict[str, Any]] = []

    def _on_console(msg: Any) -> None:
        console_entries.append(f"[{msg.type}] {msg.text}")

    def _on_page_error(err: Any) -> None:
        console_entries.append(f"[pageerror] {err}")

    def _on_response(resp: Any) -> None:
        req = resp.request
        resp_headers = resp.headers
        entry = {
            "method": req.method,
            "url": req.url,
            "status": resp.status,
            "request_traceparent": req.headers.get(TRACEPARENT_HEADER),
            "response_traceparent": resp_headers.get(TRACEPARENT_HEADER),
        }
        network_entries.append(entry)
        if state is not None:
            state.network_calls.append(entry)

    def _attach_page_listeners(page: Page) -> None:
        page.on("console", _on_console)
        page.on("pageerror", _on_page_error)

    context.on("page", _attach_page_listeners)
    context.on("response", _on_response)

    if trace_mode != "never":
        context.tracing.start(screenshots=True, snapshots=True, sources=True)

    try:
        yield context
    finally:
        failed = state is not None and state.status in ("failed", "error")
        try:
            if screenshot_mode == "always" or (screenshot_mode == "on_failure" and failed):
                for idx, page in enumerate(context.pages, start=1):
                    shot_path = qamesh_artifacts_dir / f"{slug}_{qamesh_span_id}_p{idx}.png"
                    page.screenshot(path=str(shot_path), full_page=True)
                    if state is not None:
                        state.evidence.append(
                            {
                                "kind": EvidenceKind.SCREENSHOT.value,
                                "path": str(shot_path),
                                "media_type": "image/png",
                                "sha256": _sha256_file(shot_path),
                                "description": f"Playwright screenshot for {request.node.nodeid}",
                            }
                        )
            if trace_mode == "always" or (trace_mode == "on_failure" and failed):
                trace_path = qamesh_artifacts_dir / f"{slug}_{qamesh_span_id}_trace.zip"
                context.tracing.stop(path=str(trace_path))
                if state is not None and trace_path.is_file():
                    state.evidence.append(
                        {
                            "kind": EvidenceKind.TRACE.value,
                            "path": str(trace_path),
                            "media_type": "application/zip",
                            "sha256": _sha256_file(trace_path),
                            "description": f"Playwright trace archive for {request.node.nodeid}",
                        }
                    )
            elif trace_mode != "never":
                context.tracing.stop()

            if console_entries and state is not None:
                log_path = qamesh_artifacts_dir / f"{slug}_{qamesh_span_id}_console.log"
                log_path.write_text(
                    "\n".join(redact_text(line) for line in console_entries),
                    encoding="utf-8",
                )
                state.evidence.append(
                    {
                        "kind": EvidenceKind.LOG.value,
                        "path": str(log_path),
                        "media_type": "text/plain",
                        "sha256": _sha256_file(log_path),
                        "description": f"Browser console logs for {request.node.nodeid}",
                    }
                )
            if network_entries and state is not None:
                net_path = qamesh_artifacts_dir / f"{slug}_{qamesh_span_id}_browser_net.json"
                net_path.write_text(
                    json.dumps(redact_secrets(network_entries), indent=2, default=str),
                    encoding="utf-8",
                )
                state.evidence.append(
                    {
                        "kind": EvidenceKind.NETWORK.value,
                        "path": str(net_path),
                        "media_type": "application/json",
                        "sha256": _sha256_file(net_path),
                        "description": f"Browser network requests for {request.node.nodeid}",
                    }
                )
        finally:
            context.close()
            browser.close()
            pw.stop()


@pytest.fixture()
def qamesh_page(qamesh_browser_context: BrowserContext) -> Iterator[Page]:
    """Yield a fresh Playwright Page inside qamesh_browser_context."""
    page = qamesh_browser_context.new_page()
    try:
        yield page
    finally:
        if not page.is_closed():
            page.close()


@pytest.fixture()
def qamesh_audit_accessibility(
    request: pytest.FixtureRequest,
    qamesh_span_id: str,
    qamesh_artifacts_dir: Path,
) -> Callable[..., dict[str, Any]]:
    """Run in-session axe-core/WCAG + geometry checks on an active Playwright Page."""
    state = _ACTIVE_STATE.get()
    slug = _safe_slug(request.node.nodeid)
    counter = 0

    def _audit(
        page: Page,
        *,
        assert_clean: bool = True,
        rtl: bool = False,
        min_touch_target_px: int = 24,
        axe_script_path: str | None = None,
    ) -> dict[str, Any]:
        nonlocal counter
        counter += 1
        from qamesh.engines.accessibility.models import A11yRuleThresholds
        from qamesh.engines.accessibility.scanner import (
            audit_playwright_page,
            filter_blocking_findings,
        )

        thresholds = A11yRuleThresholds(min_touch_target_px=min_touch_target_px)
        report = audit_playwright_page(
            page,
            axe_script_path=axe_script_path,
            thresholds=thresholds,
            rtl=rtl,
            min_touch_target_px=min_touch_target_px,
        )
        out_path = qamesh_artifacts_dir / f"{slug}_{qamesh_span_id}_a11y_{counter}.json"
        out_path.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
        if state is not None:
            state.evidence.append(
                {
                    "kind": EvidenceKind.ACCESSIBILITY_TREE.value,
                    "path": str(out_path),
                    "media_type": "application/json",
                    "sha256": _sha256_file(out_path),
                    "description": (
                        f"In-session accessibility audit #{counter} for {request.node.nodeid}"
                    ),
                }
            )
        if assert_clean:
            blocking_axe, blocking_geom = filter_blocking_findings(report, thresholds)
            if blocking_axe or blocking_geom:
                raise AssertionError(
                    f"Accessibility audit found {len(blocking_axe)} blocking WCAG violation(s) "
                    f"and {len(blocking_geom)} geometry issue(s)"
                )
        return report

    return _audit
