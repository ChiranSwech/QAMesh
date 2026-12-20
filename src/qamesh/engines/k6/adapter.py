"""Grafana k6 subprocess orchestrator emitting normalized EventSchemaV1 records."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import urllib.parse
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from qamesh.core.config import redact_secrets
from qamesh.core.contracts.engine import (
    EngineAdapter,
    EngineCapability,
    EngineContext,
    EngineMetadata,
    EngineResult,
    ExecutionRequest,
)
from qamesh.core.events.redaction import redact_text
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
from qamesh.core.events.trace import format_traceparent
from qamesh.core.execution.context import compute_file_sha256
from qamesh.core.execution.subprocess_utils import run_managed_subprocess
from qamesh.core.plugins.hookspecs import hookimpl
from qamesh.engines.k6.models import K6EngineOptions, K6ProfileSpec
from qamesh.engines.k6.parser import (
    evaluate_k6_sla_gates,
    extract_k6_metrics,
    extract_k6_native_threshold_failures,
    summarize_k6_timeseries,
)


def _safe_slug(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]+", "_", name).strip("_")[:80] or "k6_profile"


def _resolve_target_url(raw_url: str, base_url: str | None) -> str:
    if base_url and not urllib.parse.urlparse(raw_url).scheme:
        return urllib.parse.urljoin(base_url.rstrip("/") + "/", raw_url.lstrip("/"))
    return raw_url


def _render_generated_script(target_url: str, traceparent: str | None) -> str:
    header_line = (
        f"    headers['traceparent'] = {json.dumps(traceparent)};"
        if traceparent
        else "    // traceparent disabled"
    )
    return (
        'import http from "k6/http";\n'
        'import { check } from "k6";\n\n'
        "export default function () {\n"
        "  const headers = {};\n"
        f"{header_line}\n"
        "  const url = __ENV.QAMESH_TARGET_URL || "
        f"{json.dumps(target_url)};\n"
        "  const res = http.get(url, { headers });\n"
        '  check(res, { "status is < 400": (r) => r.status < 400 });\n'
        "}\n"
    )


class K6EngineAdapter:
    """Managed subprocess orchestrator for Grafana k6 performance profiles."""

    def __init__(self) -> None:
        self._setup_lock = threading.Lock()
        self._setup_depth = 0

    @property
    def metadata(self) -> EngineMetadata:
        return EngineMetadata(
            name="k6",
            version="0.1.0",
            layer=LayerType.PERFORMANCE,
            description=(
                "Grafana k6 performance orchestrator supporting --summary-export, time-series "
                "JSON, W3C traceparent correlation, and deterministic SLA threshold gates."
            ),
            capabilities=frozenset(
                {
                    EngineCapability.EXECUTE,
                    EngineCapability.DISCOVER,
                    EngineCapability.TRACING,
                    EngineCapability.PERFORMANCE,
                }
            ),
        )

    def validate_config(self, config: dict[str, Any]) -> None:
        K6EngineOptions.model_validate(config)

    def setup(self, context: EngineContext) -> None:
        with self._setup_lock:
            self._setup_depth += 1
        context.shared_state["k6_setup_ran"] = True

    def execute(self, request: ExecutionRequest, context: EngineContext) -> EngineResult:
        with self._setup_lock:
            if self._setup_depth <= 0:
                raise RuntimeError("K6EngineAdapter.execute called before setup()")

        opts = K6EngineOptions.model_validate(request.options)
        profiles = list(opts.profiles)
        if not profiles and opts.base_url:
            profiles = [K6ProfileSpec(name="default_load", target_url=opts.base_url)]
        if request.test_filters:
            profiles = [
                p
                for p in profiles
                if any(f.lower() in p.name.lower() for f in request.test_filters)
            ]

        if not profiles:
            raise ValueError("k6 engine requires at least one entry in 'profiles' or 'base_url'")

        root_span = new_span_id()
        events: list[EventSchemaV1] = []

        for profile in profiles:
            rem = context.remaining_timeout(request.timeout_seconds)
            if context.cancel_event.is_set() or (rem is not None and rem <= 0.0):
                timeout_ev = EventSchemaV1(
                    run_id=request.run_id,
                    trace_id=request.trace_id,
                    span_id=new_span_id(),
                    parent_span_id=root_span,
                    engine_name=self.metadata.name,
                    layer=self.metadata.layer,
                    suite_name=request.suite_name,
                    test_case=f"{profile.name}::timeout",
                    status=EventStatus.ERROR,
                    environment=request.environment,
                    error=ExecutionError(
                        error_type="TimeoutExpired",
                        message=(
                            f"Run timeout expired before k6 profile '{profile.name}' could run"
                        ),
                    ),
                    tags=["k6", "performance", "timeout"],
                    metadata={"mode": "k6_subprocess", "timed_out": True},
                )
                context.emit(timeout_ev)
                events.append(timeout_ev)
                break
            ev = self._execute_profile(
                opts=opts,
                profile=profile,
                request=request,
                context=context,
                root_span=root_span,
            )
            context.emit(ev)
            events.append(ev)
            rem_after = context.remaining_timeout()
            if (
                ev.status == EventStatus.ERROR
                and ev.error
                and ev.error.error_type == "TimeoutExpired"
                and (context.cancel_event.is_set() or (rem_after is not None and rem_after <= 0.0))
            ):
                break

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
            engine_name=self.metadata.name,
            status=run_status,
            events=events,
            exit_code=exit_code,
            summary={"profiles": len(events), "mode": "k6_subprocess"},
        )

    def _execute_profile(
        self,
        *,
        opts: K6EngineOptions,
        profile: K6ProfileSpec,
        request: ExecutionRequest,
        context: EngineContext,
        root_span: str,
    ) -> EventSchemaV1:
        span_id = new_span_id()
        traceparent = (
            format_traceparent(request.trace_id, span_id) if opts.propagate_traceparent else None
        )
        slug = _safe_slug(profile.name)
        profile_dir = context.artifacts_dir / slug
        profile_dir.mkdir(parents=True, exist_ok=True)

        summary_path = profile_dir / "summary-export.json"
        timeseries_path = profile_dir / "timeseries.ndjson"

        if profile.script_path:
            script_file = Path(profile.script_path).resolve()
        elif profile.inline_script:
            script_file = profile_dir / f"{slug}.js"
            script_file.write_text(profile.inline_script, encoding="utf-8")
        elif profile.target_url or opts.base_url:
            resolved_target = _resolve_target_url(
                profile.target_url or opts.base_url or "",
                opts.base_url,
            )
            script_file = profile_dir / f"{slug}.js"
            script_file.write_text(
                _render_generated_script(resolved_target, traceparent),
                encoding="utf-8",
            )
        else:
            raise ValueError(
                f"k6 profile '{profile.name}' needs 'script_path', 'inline_script', or 'target_url'"
            )

        if opts.k6_command:
            cmd = [
                arg.replace("{script}", str(script_file))
                .replace("{summary}", str(summary_path))
                .replace("{timeseries}", str(timeseries_path))
                for arg in opts.k6_command
            ]
        else:
            k6_bin = shutil.which(opts.k6_binary)
            if k6_bin is None:
                raise RuntimeError(
                    f"k6 binary '{opts.k6_binary}' not found on PATH. "
                    "Install Grafana k6 or set 'k6_command'."
                )
            cmd = [
                k6_bin,
                "run",
                "--summary-export",
                str(summary_path),
                "--vus",
                str(profile.vus),
                "--duration",
                profile.duration,
            ]
            if opts.capture_timeseries:
                cmd.extend(["--out", f"json={timeseries_path}"])
            cmd.extend(["--tag", f"qamesh_run={request.run_id}"])
            cmd.extend(["--tag", f"qamesh_trace={request.trace_id}"])
            cmd.extend(profile.k6_args)
            cmd.append(str(script_file))

        env = os.environ.copy()
        env["QAMESH_RUN_ID"] = request.run_id
        env["QAMESH_TRACE_ID"] = request.trace_id
        env["QAMESH_K6_SUMMARY_EXPORT"] = str(summary_path)
        env["QAMESH_K6_TIMESERIES_JSON"] = str(timeseries_path)
        if traceparent:
            env["TRACEPARENT"] = traceparent
            env["QAMESH_TRACEPARENT"] = traceparent
        if profile.target_url or opts.base_url:
            env["QAMESH_TARGET_URL"] = _resolve_target_url(
                profile.target_url or opts.base_url or "",
                opts.base_url,
            )
        env.update(profile.env)

        started_at = datetime.now(UTC)
        rem_timeout = context.remaining_timeout(request.timeout_seconds)
        effective_timeout = (
            max(0.001, rem_timeout) if rem_timeout is not None else request.timeout_seconds
        )
        try:
            proc = run_managed_subprocess(
                cmd,
                env=env,
                timeout_seconds=effective_timeout,
                context=context,
            )
        except subprocess.TimeoutExpired as exc:
            ended_at = datetime.now(UTC)
            stdout_path = profile_dir / "k6-stdout.log"
            stdout_path.write_text(
                redact_text(
                    f"k6 timed out after {effective_timeout}s: {' '.join(cmd)}\n"
                    f"STDOUT:\n{exc.stdout or ''}\n\nSTDERR:\n{exc.stderr or ''}"
                ),
                encoding="utf-8",
            )
            return EventSchemaV1(
                run_id=request.run_id,
                trace_id=request.trace_id,
                span_id=span_id,
                parent_span_id=root_span,
                engine_name=self.metadata.name,
                layer=self.metadata.layer,
                suite_name=request.suite_name,
                test_case=profile.name,
                status=EventStatus.ERROR,
                started_at=started_at,
                ended_at=ended_at,
                environment=request.environment,
                device_info={"vus": profile.vus, "duration": profile.duration},
                evidence=[
                    EvidenceRef(
                        kind=EvidenceKind.LOG,
                        path=str(stdout_path),
                        media_type="text/plain",
                        sha256=compute_file_sha256(stdout_path),
                        description=f"k6 timeout logs for {profile.name}",
                    )
                ],
                error=ExecutionError(
                    error_type="TimeoutExpired",
                    message=f"k6 profile '{profile.name}' exceeded timeout of {effective_timeout}s",
                ),
                tags=profile.tags or ["k6", "performance"],
                metadata={"traceparent": traceparent, "timed_out": True},
            )
        ended_at = datetime.now(UTC)

        stdout_path = profile_dir / "k6-stdout.log"
        stdout_path.write_text(
            redact_secrets(f"STDOUT:\n{proc.stdout}\n\nSTDERR:\n{proc.stderr}"),
            encoding="utf-8",
        )

        evidence_refs: list[EvidenceRef] = [
            EvidenceRef(
                kind=EvidenceKind.LOG,
                path=str(stdout_path),
                media_type="text/plain",
                sha256=compute_file_sha256(stdout_path),
                description=f"k6 execution logs for {profile.name}",
            )
        ]

        summary_payload: dict[str, Any] = {}
        summary_parse_error: str | None = None
        if summary_path.is_file():
            try:
                raw_sum = json.loads(summary_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raw_sum = None
                summary_parse_error = f"Corrupt k6 summary JSON ({summary_path.name}): {exc}"
            if isinstance(raw_sum, dict):
                summary_payload = raw_sum
                summary_path.write_text(
                    json.dumps(redact_secrets(summary_payload), indent=2, default=str),
                    encoding="utf-8",
                )
                evidence_refs.append(
                    EvidenceRef(
                        kind=EvidenceKind.REPORT,
                        path=str(summary_path),
                        media_type="application/json",
                        sha256=compute_file_sha256(summary_path),
                        description=f"k6 summary export JSON for {profile.name}",
                    )
                )

        ts_summary: dict[str, Any] = {}
        if opts.capture_timeseries and timeseries_path.is_file():
            ts_summary = summarize_k6_timeseries(timeseries_path)
            raw_ndjson = timeseries_path.read_text(encoding="utf-8", errors="replace")
            timeseries_path.write_text(redact_text(raw_ndjson), encoding="utf-8")
            ts_summary_path = profile_dir / "timeseries-summary.json"
            ts_summary_path.write_text(
                json.dumps(redact_secrets(ts_summary), indent=2, default=str),
                encoding="utf-8",
            )
            evidence_refs.append(
                EvidenceRef(
                    kind=EvidenceKind.REPORT,
                    path=str(ts_summary_path),
                    media_type="application/json",
                    sha256=compute_file_sha256(ts_summary_path),
                    description=f"k6 time-series aggregation for {profile.name}",
                )
            )

        metrics = extract_k6_metrics(summary_payload)
        if ts_summary.get("point_count"):
            metrics["timeseries_points"] = float(ts_summary["point_count"])

        gates = [*opts.global_thresholds, *profile.thresholds]
        sla_violations = evaluate_k6_sla_gates(metrics, gates)
        native_failures = extract_k6_native_threshold_failures(summary_payload)

        status = EventStatus.PASSED
        error_obj: ExecutionError | None = None
        if summary_parse_error is not None and not summary_payload:
            status = EventStatus.ERROR
            error_obj = ExecutionError(
                error_type="K6SummaryParseError",
                message=summary_parse_error,
                stack_trace=(proc.stderr or proc.stdout)[-3000:] or None,
            )
        elif sla_violations or native_failures or proc.returncode != 0:
            if proc.returncode not in {0, 99} and not summary_payload:
                status = EventStatus.ERROR
                error_obj = ExecutionError(
                    error_type="K6ExecutionError",
                    message=f"k6 exited with code {proc.returncode} for profile '{profile.name}'",
                    stack_trace=(proc.stderr or proc.stdout)[-3000:] or None,
                )
            else:
                status = EventStatus.FAILED
                msgs = [str(v["message"]) for v in sla_violations] + native_failures
                if not msgs:
                    msgs = [f"k6 exited with code {proc.returncode}"]
                error_obj = ExecutionError(
                    error_type="PerformanceSLAViolationError",
                    message="; ".join(msgs)[:600],
                    details={
                        "returncode": proc.returncode,
                        "sla_violations": sla_violations,
                        "native_threshold_failures": native_failures,
                    },
                )

        return EventSchemaV1(
            run_id=request.run_id,
            trace_id=request.trace_id,
            span_id=span_id,
            parent_span_id=root_span,
            engine_name=self.metadata.name,
            layer=self.metadata.layer,
            suite_name=request.suite_name,
            test_case=profile.name,
            status=status,
            started_at=started_at,
            ended_at=ended_at,
            environment=request.environment,
            device_info={"vus": profile.vus, "duration": profile.duration},
            metrics=metrics,
            evidence=evidence_refs,
            error=error_obj,
            tags=profile.tags or ["k6", "performance"],
            metadata={
                "traceparent": traceparent,
                "returncode": proc.returncode,
                "timeseries_points": ts_summary.get("point_count", 0),
                "sla_violations": sla_violations,
            },
        )

    def teardown(self, context: EngineContext) -> None:
        with self._setup_lock:
            self._setup_depth = max(0, self._setup_depth - 1)
        context.shared_state["k6_teardown_ran"] = True


class K6EnginePlugin:
    """Built-in pluggy plugin exposing K6EngineAdapter."""

    @hookimpl
    def qamesh_register_engines(self) -> list[EngineAdapter]:
        return [K6EngineAdapter()]
