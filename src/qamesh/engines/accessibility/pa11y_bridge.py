"""Optional Pa11y CLI runner bridge for standalone URL accessibility audits."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import urllib.parse
from datetime import UTC, datetime
from typing import Any

from qamesh.core.config import redact_secrets
from qamesh.core.contracts.engine import EngineContext, EngineResult, ExecutionRequest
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
from qamesh.engines.accessibility.models import A11yTargetSpec, AccessibilityEngineOptions


def _resolve_target_url(raw_url: str, base_url: str | None) -> str:
    if base_url and not urllib.parse.urlparse(raw_url).scheme:
        return urllib.parse.urljoin(base_url.rstrip("/") + "/", raw_url.lstrip("/"))
    return raw_url


def run_pa11y_bridge(
    opts: AccessibilityEngineOptions,
    request: ExecutionRequest,
    context: EngineContext,
) -> EngineResult:
    """Run Pa11y JSON CLI audits across configured targets and normalize into EventSchemaV1."""
    targets = list(opts.targets)
    if not targets and opts.base_url:
        targets = [A11yTargetSpec(name="base_url", url=opts.base_url)]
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
        raise ValueError("Accessibility Pa11y mode requires at least one target URL or base_url")

    root_span = new_span_id()
    artifacts_root = context.artifacts_dir / "pa11y"
    artifacts_root.mkdir(parents=True, exist_ok=True)

    events: list[EventSchemaV1] = []
    for idx, target in enumerate(targets):
        resolved_url = _resolve_target_url(target.url, opts.base_url)
        span_id = new_span_id()
        traceparent = (
            format_traceparent(request.trace_id, span_id) if opts.propagate_traceparent else None
        )

        if opts.pa11y_command:
            cmd = [arg.replace("{url}", resolved_url) for arg in opts.pa11y_command]
            if "{url}" not in " ".join(opts.pa11y_command):
                cmd.append(resolved_url)
        else:
            pa11y_bin = shutil.which("pa11y")
            if pa11y_bin is None:
                raise RuntimeError(
                    "pa11y CLI is not installed on PATH. "
                    "Install Pa11y or use mode='playwright_axe'."
                )
            cmd = [
                pa11y_bin,
                "--reporter",
                "json",
                "--standard",
                opts.pa11y_standard,
                *opts.pa11y_args,
                resolved_url,
            ]

        env = os.environ.copy()
        env["QAMESH_RUN_ID"] = request.run_id
        env["QAMESH_TRACE_ID"] = request.trace_id
        if traceparent:
            env["TRACEPARENT"] = traceparent

        started_at = datetime.now(UTC)
        rem_timeout = context.remaining_timeout(request.timeout_seconds)
        effective_timeout = (
            max(0.001, rem_timeout) if rem_timeout is not None else request.timeout_seconds
        )
        slug = re.sub(r"[^a-zA-Z0-9._-]+", "_", target.name).strip("_")[:60] or "target"
        try:
            proc = run_managed_subprocess(
                cmd,
                env=env,
                timeout_seconds=effective_timeout,
                context=context,
            )
        except subprocess.TimeoutExpired as exc:
            ended_at = datetime.now(UTC)
            timeout_log = artifacts_root / f"{idx + 1}_{slug}.pa11y-timeout.log"
            timeout_log.write_text(
                redact_text(
                    f"Pa11y timed out after {effective_timeout}s: {' '.join(cmd)}\n"
                    f"STDOUT:\n{exc.stdout or ''}\n\nSTDERR:\n{exc.stderr or ''}\n"
                ),
                encoding="utf-8",
            )
            timeout_ev = EventSchemaV1(
                run_id=request.run_id,
                trace_id=request.trace_id,
                span_id=span_id,
                parent_span_id=root_span,
                engine_name="accessibility",
                layer=LayerType.ACCESSIBILITY,
                suite_name=request.suite_name,
                test_case=f"pa11y :: {target.name}",
                status=EventStatus.ERROR,
                started_at=started_at,
                ended_at=ended_at,
                environment=request.environment,
                device_info={"scanner": "pa11y", "standard": opts.pa11y_standard},
                evidence=[
                    EvidenceRef(
                        kind=EvidenceKind.LOG,
                        path=str(timeout_log),
                        media_type="text/plain",
                        sha256=compute_file_sha256(timeout_log),
                        description=f"Pa11y timeout log for {resolved_url}",
                    )
                ],
                error=ExecutionError(
                    error_type="TimeoutExpired",
                    message=f"Pa11y timed out after {effective_timeout}s on '{resolved_url}'",
                ),
                tags=target.tags or ["accessibility", "pa11y"],
                metadata={
                    "mode": "pa11y",
                    "url": resolved_url,
                    "traceparent": traceparent,
                    "timed_out": True,
                },
            )
            context.emit(timeout_ev)
            events.append(timeout_ev)
            rem_after = context.remaining_timeout()
            if context.cancel_event.is_set() or (rem_after is not None and rem_after <= 0.0):
                break
            continue
        ended_at = datetime.now(UTC)

        issues: list[dict[str, Any]] = []
        parse_error: str | None = None
        raw_out = proc.stdout.strip()
        if raw_out:
            try:
                parsed = json.loads(raw_out)
                if isinstance(parsed, list):
                    issues = [i for i in parsed if isinstance(i, dict)]
                elif isinstance(parsed, dict) and isinstance(parsed.get("issues"), list):
                    issues = [i for i in parsed["issues"] if isinstance(i, dict)]
            except json.JSONDecodeError as exc:
                parse_error = f"Pa11y emitted malformed JSON output: {exc}"

        report_path = artifacts_root / f"{idx + 1}_{slug}.pa11y.json"
        report_payload = {
            "scanner": "pa11y",
            "standard": opts.pa11y_standard,
            "url": resolved_url,
            "returncode": proc.returncode,
            "issues": issues,
            "stderr": proc.stderr[-2000:] if proc.stderr else "",
        }
        report_path.write_text(
            json.dumps(redact_secrets(report_payload), indent=2, default=str),
            encoding="utf-8",
        )

        error_issues = [i for i in issues if str(i.get("type") or "").lower() == "error"]
        warning_issues = [i for i in issues if str(i.get("type") or "").lower() == "warning"]

        if error_issues:
            status = EventStatus.FAILED
            err = ExecutionError(
                error_type="Pa11yViolationError",
                message=f"Pa11y detected {len(error_issues)} error(s) on '{resolved_url}'",
                details={"issues": error_issues[:10]},
            )
        elif parse_error is not None:
            status = EventStatus.ERROR
            err = ExecutionError(
                error_type="Pa11yParseError",
                message=parse_error,
                stack_trace=redact_text(proc.stderr or proc.stdout)[-2000:] or None,
            )
        elif proc.returncode not in {0, 2}:
            # Pa11y uses exit code 2 for accessibility errors, >=1 for runtime failures.
            status = EventStatus.ERROR
            err = ExecutionError(
                error_type="Pa11yRunnerError",
                message=f"Pa11y failed with code {proc.returncode} on '{resolved_url}'",
                stack_trace=(proc.stderr or proc.stdout)[-2000:] or None,
            )
        elif proc.returncode != 0 and not issues:
            status = EventStatus.FAILED
            err = ExecutionError(
                error_type="Pa11yViolationError",
                message=f"Pa11y exited with code {proc.returncode} on '{resolved_url}'",
            )
        else:
            status = EventStatus.PASSED
            err = None

        ev = EventSchemaV1(
            run_id=request.run_id,
            trace_id=request.trace_id,
            span_id=span_id,
            parent_span_id=root_span,
            engine_name="accessibility",
            layer=LayerType.ACCESSIBILITY,
            suite_name=request.suite_name,
            test_case=f"pa11y :: {target.name}",
            status=status,
            started_at=started_at,
            ended_at=ended_at,
            environment=request.environment,
            device_info={"scanner": "pa11y", "standard": opts.pa11y_standard},
            metrics={
                "a11y_errors": float(len(error_issues)),
                "a11y_warnings": float(len(warning_issues)),
                "a11y_total_issues": float(len(issues)),
            },
            evidence=[
                EvidenceRef(
                    kind=EvidenceKind.ACCESSIBILITY_TREE,
                    path=str(report_path),
                    media_type="application/json",
                    sha256=compute_file_sha256(report_path),
                    description=f"Pa11y JSON audit for {resolved_url}",
                )
            ],
            error=err,
            tags=target.tags or ["accessibility", "pa11y"],
            metadata={
                "mode": "pa11y",
                "url": resolved_url,
                "traceparent": traceparent,
            },
        )
        context.emit(ev)
        events.append(ev)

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
            "mode": "pa11y",
            "standard": opts.pa11y_standard,
            "targets": len(events),
        },
    )
