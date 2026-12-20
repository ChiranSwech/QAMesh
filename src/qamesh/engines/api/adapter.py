"""HTTPX + pytest API engine adapter for QAMesh."""

from __future__ import annotations

import importlib.util
import json
import re
import threading
import time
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
    inject_traceparent_headers,
    should_propagate_trace,
)
from qamesh.core.execution.context import compute_file_sha256
from qamesh.core.plugins.hookspecs import hookimpl
from qamesh.engines._pytest_bridge import run_pytest_suite
from qamesh.engines.api.client import summarize_httpx_exchange
from qamesh.engines.api.models import ApiEngineOptions, ApiRequestSpec

_VAR_PATTERN = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")


def _safe_slug(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]+", "_", name).strip("_")[:80] or "request"


def _resolve_dot_path(payload: Any, path: str) -> tuple[bool, Any]:
    current = payload
    for segment in path.split("."):
        if isinstance(current, dict) and segment in current:
            current = current[segment]
        elif isinstance(current, list) and segment.isdigit():
            idx = int(segment)
            if 0 <= idx < len(current):
                current = current[idx]
            else:
                return False, None
        else:
            return False, None
    return True, current


def _dict_contains_subset(actual: Any, expected: dict[str, Any]) -> str | None:
    if not isinstance(actual, dict):
        return f"Expected JSON object, got {type(actual).__name__}"
    for key, exp_val in expected.items():
        if key not in actual:
            return f"Missing expected JSON key '{key}'"
        act_val = actual[key]
        if isinstance(exp_val, dict):
            nested_err = _dict_contains_subset(act_val, exp_val)
            if nested_err is not None:
                return f"{key}.{nested_err}"
        elif act_val != exp_val:
            return f"JSON key '{key}' expected {exp_val!r}, got {act_val!r}"
    return None


def _interpolate_value(value: Any, variables: dict[str, Any]) -> Any:
    if isinstance(value, str):
        return _VAR_PATTERN.sub(
            lambda m: str(variables[m.group(1)]) if m.group(1) in variables else m.group(0),
            value,
        )
    if isinstance(value, dict):
        return {k: _interpolate_value(v, variables) for k, v in value.items()}
    if isinstance(value, list):
        return [_interpolate_value(v, variables) for v in value]
    return value


class ApiEngineAdapter:
    """Dual-mode API engine adapter supporting declarative HTTPX checks and pytest suites."""

    def __init__(self) -> None:
        self._setup_lock = threading.Lock()
        self._setup_depth = 0

    @property
    def metadata(self) -> EngineMetadata:
        return EngineMetadata(
            name="api",
            version="0.1.0",
            layer=LayerType.API,
            description=(
                "HTTPX and pytest API engine adapter with W3C traceparent correlation "
                "and redacted network evidence capture."
            ),
            capabilities=frozenset(
                {
                    EngineCapability.EXECUTE,
                    EngineCapability.DISCOVER,
                    EngineCapability.TRACING,
                }
            ),
        )

    def validate_config(self, config: dict[str, Any]) -> None:
        ApiEngineOptions.model_validate(config)

    def setup(self, context: EngineContext) -> None:
        with self._setup_lock:
            self._setup_depth += 1
        context.shared_state["api_setup_ran"] = True

    def execute(self, request: ExecutionRequest, context: EngineContext) -> EngineResult:
        with self._setup_lock:
            if self._setup_depth <= 0:
                raise RuntimeError("ApiEngineAdapter.execute called before setup()")

        opts = ApiEngineOptions.model_validate(request.options)
        resolved_mode = self._resolve_mode(opts)

        if resolved_mode == "pytest":
            if importlib.util.find_spec("pytest") is None:
                raise RuntimeError(
                    "pytest is not installed. Install API dependencies with: "
                    "pip install 'qamesh[api]'"
                )
            pytest_paths = opts.pytest_paths or ["tests/api"]
            return run_pytest_suite(
                engine_name=self.metadata.name,
                layer=self.metadata.layer,
                request=request,
                context=context,
                pytest_paths=pytest_paths,
                pytest_args=opts.pytest_args,
                base_url=opts.base_url,
                auto_inject_traceparent=opts.auto_inject_traceparent and opts.propagate_traceparent,
                extra_tags=["api", "pytest"],
            )

        if importlib.util.find_spec("httpx") is None:
            raise RuntimeError(
                "httpx is not installed. Install API dependencies with: pip install 'qamesh[api]'"
            )
        return self._execute_httpx_specs(opts, request, context)

    def teardown(self, context: EngineContext) -> None:
        with self._setup_lock:
            self._setup_depth = max(0, self._setup_depth - 1)
        context.shared_state["api_teardown_ran"] = True

    @staticmethod
    def _resolve_mode(opts: ApiEngineOptions) -> str:
        if opts.mode != "auto":
            return opts.mode
        if opts.requests:
            return "httpx"
        if opts.pytest_paths or Path("tests/api").is_dir():
            return "pytest"
        raise ValueError(
            "ApiEngineAdapter requires either 'requests' or 'pytest_paths' in engine options "
            "(or a 'tests/api' directory)."
        )

    def _execute_httpx_specs(
        self,
        opts: ApiEngineOptions,
        request: ExecutionRequest,
        context: EngineContext,
    ) -> EngineResult:
        import httpx

        specs = list(opts.requests)
        if not specs:
            raise ValueError("API engine in 'httpx' mode requires at least one entry in 'requests'")

        if request.test_filters:
            filters = [flt.lower() for flt in request.test_filters]
            specs = [spec for spec in specs if any(flt in spec.name.lower() for flt in filters)]

        root_span = new_span_id()
        events: list[EventSchemaV1] = []
        extracted_vars: dict[str, Any] = {}

        if not specs:
            skipped = EventSchemaV1(
                run_id=request.run_id,
                trace_id=request.trace_id,
                span_id=new_span_id(),
                parent_span_id=root_span,
                engine_name=self.metadata.name,
                layer=self.metadata.layer,
                suite_name=request.suite_name,
                test_case="api::filtered_empty",
                status=EventStatus.SKIPPED,
                environment=request.environment,
                tags=["api", "httpx"],
                metadata={"mode": "httpx", "reason": "no requests matched test_filters"},
            )
            context.emit(skipped)
            return EngineResult(
                engine_name=self.metadata.name,
                status=RunStatus.PASSED,
                events=[skipped],
                exit_code=0,
                summary={"mode": "httpx", "executed": 0, "skipped": 1},
            )

        allowed_origins: set[str] = {
            origin
            for item in [opts.base_url, *opts.trace_propagate_origins, *(s.url for s in specs)]
            if (origin := extract_origin(item)) is not None
        }

        def _strip_off_origin_trace(req: Any) -> None:
            if not opts.propagate_traceparent or not opts.follow_redirects:
                return
            if not should_propagate_trace(
                str(req.url),
                allowed_origins,
                opts.trace_propagate_all,
            ):
                if TRACEPARENT_HEADER in req.headers:
                    del req.headers[TRACEPARENT_HEADER]
                if TRACESTATE_HEADER in req.headers:
                    del req.headers[TRACESTATE_HEADER]

        rem_client = context.remaining_timeout(opts.timeout_seconds)
        effective_client_timeout = (
            max(0.001, rem_client) if rem_client is not None else opts.timeout_seconds
        )
        client_kwargs: dict[str, Any] = {
            "headers": dict(opts.default_headers),
            "timeout": effective_client_timeout,
            "verify": opts.verify_ssl,
            "follow_redirects": opts.follow_redirects,
            "event_hooks": {"request": [_strip_off_origin_trace]},
        }
        if opts.base_url:
            client_kwargs["base_url"] = opts.base_url

        with httpx.Client(**client_kwargs) as client:
            unregister_cancel = context.register_cancel_hook(client.close)
            try:
                for spec in specs:
                    context.check_cancelled()
                    rem_loop = context.remaining_timeout()
                    if rem_loop is not None and rem_loop <= 0.0:
                        raise TimeoutError("API execution exceeded remaining run deadline")
                    ev = self._run_single_request(
                        client=client,
                        spec=spec,
                        opts=opts,
                        request=request,
                        context=context,
                        root_span=root_span,
                        variables=extracted_vars,
                    )
                    context.emit(ev)
                    events.append(ev)
            finally:
                unregister_cancel()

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
            summary={"mode": "httpx", "executed": len(events)},
        )

    def _run_single_request(
        self,
        *,
        client: Any,
        spec: ApiRequestSpec,
        opts: ApiEngineOptions,
        request: ExecutionRequest,
        context: EngineContext,
        root_span: str,
        variables: dict[str, Any],
    ) -> EventSchemaV1:
        span_id = new_span_id()
        traceparent = (
            format_traceparent(request.trace_id, span_id) if opts.propagate_traceparent else None
        )
        tracestate = format_tracestate(request.run_id)
        started_at = datetime.now(UTC)

        resolved_url = str(_interpolate_value(spec.url, variables))
        resolved_headers = _interpolate_value(dict(spec.headers), variables)
        if opts.propagate_traceparent:
            resolved_origin = extract_origin(
                resolved_url if resolved_url.startswith(("http://", "https://")) else opts.base_url
            )
            spec_origins: set[str] = {
                origin
                for item in [opts.base_url, *opts.trace_propagate_origins, resolved_origin]
                if (origin := extract_origin(item)) is not None
            }
            target_full_url = (
                resolved_url
                if resolved_url.startswith(("http://", "https://"))
                else (
                    f"{opts.base_url.rstrip('/')}/{resolved_url.lstrip('/')}"
                    if opts.base_url
                    else resolved_url
                )
            )
            if (
                opts.trace_propagate_all
                or not opts.trace_propagate_origins
                or should_propagate_trace(target_full_url, spec_origins, opts.trace_propagate_all)
            ):
                resolved_headers = inject_traceparent_headers(
                    resolved_headers,
                    request.trace_id,
                    span_id,
                    tracestate=tracestate,
                    overwrite=False,
                )
        resolved_params = _interpolate_value(dict(spec.params), variables)
        resolved_json = (
            _interpolate_value(spec.json_body, variables) if spec.json_body is not None else None
        )
        resolved_data = _interpolate_value(spec.data, variables) if spec.data is not None else None

        evidence_refs: list[EvidenceRef] = []
        metrics: dict[str, float] = {}
        metadata: dict[str, Any] = {
            "mode": "httpx",
            "method": spec.method,
            "url": resolved_url,
            "traceparent": traceparent,
        }

        t0 = time.perf_counter()
        try:
            base_req_timeout = (
                spec.timeout_seconds if spec.timeout_seconds is not None else opts.timeout_seconds
            )
            rem_s = context.remaining_timeout(base_req_timeout)
            req_timeout = max(0.001, rem_s) if rem_s is not None else base_req_timeout
            httpx_req = client.build_request(
                method=spec.method,
                url=resolved_url,
                headers=resolved_headers,
                params=resolved_params or None,
                json=resolved_json,
                data=resolved_data,
                timeout=req_timeout,
            )
            response = client.send(httpx_req)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            ended_at = datetime.now(UTC)

            exchange = summarize_httpx_exchange(httpx_req, response, elapsed_ms=elapsed_ms)
            if opts.capture_network_evidence:
                evidence_path = context.artifacts_dir / f"{_safe_slug(spec.name)}_{span_id}.json"
                evidence_path.write_text(json.dumps(exchange, indent=2), encoding="utf-8")
                evidence_refs.append(
                    EvidenceRef(
                        kind=EvidenceKind.NETWORK,
                        path=str(evidence_path),
                        media_type="application/json",
                        sha256=compute_file_sha256(evidence_path),
                        description=f"Redacted HTTP exchange for {spec.method} {resolved_url}",
                    )
                )

            metrics["status_code"] = float(response.status_code)
            metrics["latency_ms"] = round(elapsed_ms, 3)
            metrics["response_bytes"] = float(len(response.content))
            if exchange.get("response_traceparent"):
                metadata["correlated_traceparents"] = [str(exchange["response_traceparent"])]

            failure_reasons = self._evaluate_assertions(
                spec, response, elapsed_ms, variables=variables
            )
            if not failure_reasons and spec.extract:
                try:
                    parsed = response.json()
                    for var_name, dot_path in spec.extract.items():
                        found, val = _resolve_dot_path(parsed, dot_path)
                        if not found:
                            failure_reasons.append(
                                f"Failed to extract '{var_name}' from JSON path '{dot_path}'"
                            )
                        else:
                            variables[var_name] = val
                except Exception as exc:
                    failure_reasons.append(f"Response is not valid JSON for extraction: {exc}")

            status = EventStatus.FAILED if failure_reasons else EventStatus.PASSED
            error_obj = (
                ExecutionError(
                    error_type="ApiAssertionError",
                    message="; ".join(failure_reasons),
                    details={"status_code": response.status_code, "url": str(httpx_req.url)},
                )
                if failure_reasons
                else None
            )

        except Exception as exc:
            rem_left = context.remaining_timeout()
            if context.cancel_event.is_set():
                context.check_cancelled()
            if rem_left is not None and rem_left <= 0.0 and "timeout" in type(exc).__name__.lower():
                raise TimeoutError(redact_text(str(exc))) from exc
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            ended_at = datetime.now(UTC)
            metrics["latency_ms"] = round(elapsed_ms, 3)
            if opts.capture_network_evidence:
                err_path = context.artifacts_dir / f"{_safe_slug(spec.name)}_{span_id}_error.json"
                err_path.write_text(
                    json.dumps(
                        redact_secrets(
                            {
                                "method": spec.method,
                                "url": resolved_url,
                                "request_traceparent": traceparent,
                                "error_type": type(exc).__name__,
                                "message": str(exc),
                            }
                        ),
                        indent=2,
                        default=str,
                    ),
                    encoding="utf-8",
                )
                evidence_refs.append(
                    EvidenceRef(
                        kind=EvidenceKind.NETWORK,
                        path=str(err_path),
                        media_type="application/json",
                        sha256=compute_file_sha256(err_path),
                        description=f"Failed HTTP request details for {spec.name}",
                    )
                )
            status = EventStatus.FAILED
            error_obj = ExecutionError(
                error_type=type(exc).__name__,
                message=redact_text(str(exc)) or f"HTTP request failed for {spec.name}",
            )

        return EventSchemaV1(
            run_id=request.run_id,
            trace_id=request.trace_id,
            span_id=span_id,
            parent_span_id=root_span,
            engine_name=self.metadata.name,
            layer=self.metadata.layer,
            suite_name=request.suite_name,
            test_case=spec.name,
            status=status,
            started_at=started_at,
            ended_at=ended_at,
            duration_ms=round(elapsed_ms, 3),
            environment=request.environment,
            metrics=metrics,
            evidence=evidence_refs,
            error=error_obj,
            tags=sorted({"api", "httpx", *spec.tags}),
            metadata=metadata,
        )

    @staticmethod
    def _evaluate_assertions(
        spec: ApiRequestSpec,
        response: Any,
        elapsed_ms: float,
        *,
        variables: dict[str, Any] | None = None,
    ) -> list[str]:
        failures: list[str] = []
        active_vars = variables or {}

        if spec.expected_status is None:
            if not (200 <= response.status_code < 300):
                failures.append(f"Expected 2xx status, got {response.status_code}")
        elif isinstance(spec.expected_status, int):
            if response.status_code != spec.expected_status:
                failures.append(
                    f"Expected status {spec.expected_status}, got {response.status_code}"
                )
        elif response.status_code not in spec.expected_status:
            failures.append(
                f"Expected status in {spec.expected_status}, got {response.status_code}"
            )

        for hdr_name, expected_hdr_val in spec.expected_headers.items():
            resolved_hdr_val = str(_interpolate_value(expected_hdr_val, active_vars))
            actual_hdr_val = response.headers.get(hdr_name)
            if actual_hdr_val is None:
                failures.append(f"Missing expected response header '{hdr_name}'")
            elif resolved_hdr_val.lower() not in actual_hdr_val.lower():
                failures.append(
                    f"Header '{hdr_name}' expected '{resolved_hdr_val}', got '{actual_hdr_val}'"
                )

        if spec.expected_text_contains is not None:
            resolved_text = str(_interpolate_value(spec.expected_text_contains, active_vars))
            if resolved_text not in response.text:
                failures.append(
                    f"Response text did not contain expected substring {resolved_text!r}"
                )

        if spec.expected_json_contains is not None or spec.expected_json_paths:
            try:
                parsed_json = response.json()
            except Exception as exc:
                failures.append(f"Expected JSON response body, failed to parse: {exc}")
                parsed_json = None

            if parsed_json is not None:
                if spec.expected_json_contains is not None:
                    resolved_subset = _interpolate_value(spec.expected_json_contains, active_vars)
                    subset_err = _dict_contains_subset(parsed_json, resolved_subset)
                    if subset_err is not None:
                        failures.append(subset_err)

                for dot_path, expectation in spec.expected_json_paths.items():
                    resolved_expectation = _interpolate_value(expectation, active_vars)
                    found, actual_val = _resolve_dot_path(parsed_json, dot_path)
                    if isinstance(resolved_expectation, dict):
                        if resolved_expectation.get("exists") is True and not found:
                            failures.append(f"Expected JSON path '{dot_path}' to exist")
                        elif resolved_expectation.get("exists") is False and found:
                            failures.append(f"Expected JSON path '{dot_path}' not to exist")
                        elif resolved_expectation.get("not_empty") is True and (
                            not found or not actual_val
                        ):
                            failures.append(f"Expected JSON path '{dot_path}' to be non-empty")
                        if (
                            "equals" in resolved_expectation
                            and actual_val != resolved_expectation["equals"]
                        ):
                            failures.append(
                                f"JSON path '{dot_path}' expected "
                                f"{resolved_expectation['equals']!r}, got {actual_val!r}"
                            )
                        if "contains" in resolved_expectation and (
                            not found
                            or str(resolved_expectation["contains"]) not in str(actual_val)
                        ):
                            failures.append(
                                f"JSON path '{dot_path}' expected to contain "
                                f"{resolved_expectation['contains']!r}, got {actual_val!r}"
                            )
                    elif not found or actual_val != resolved_expectation:
                        failures.append(
                            f"JSON path '{dot_path}' expected {resolved_expectation!r}, "
                            f"got {actual_val!r}"
                        )

        if spec.max_latency_ms is not None and elapsed_ms > spec.max_latency_ms:
            failures.append(
                f"Latency {elapsed_ms:.2f}ms exceeded SLA max_latency_ms={spec.max_latency_ms}"
            )

        return failures


class ApiEnginePlugin:
    """pluggy plugin exposing ApiEngineAdapter via qamesh.engines entry point."""

    @hookimpl
    def qamesh_register_engines(self) -> list[EngineAdapter]:
        return [ApiEngineAdapter()]
