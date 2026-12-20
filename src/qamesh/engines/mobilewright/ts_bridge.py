"""TypeScript / Node Mobilewright suite bridge and JSON report normalizer."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from qamesh.core.config.loader import redact_text
from qamesh.core.contracts.engine import EngineContext, EngineResult, ExecutionRequest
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
    format_traceparent,
    format_tracestate,
)
from qamesh.core.execution.context import compute_file_sha256
from qamesh.core.execution.subprocess_utils import run_managed_subprocess
from qamesh.engines.mobilewright.models import MobilewrightEngineOptions

_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[mGKHF]")


def strip_ansi(text: str) -> str:
    """Remove ANSI escape sequences from Mobilewright CLI output."""
    return _ANSI_ESCAPE_RE.sub("", text)


def _parse_iso_datetime(value: str | None) -> datetime:
    if not value:
        return datetime.now(UTC)
    cleaned = value.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(cleaned)
    except ValueError:
        return datetime.now(UTC)
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _map_status(raw_status: str) -> EventStatus:
    mapping = {
        "passed": EventStatus.PASSED,
        "expected": EventStatus.PASSED,
        "skipped": EventStatus.SKIPPED,
        "failed": EventStatus.FAILED,
        "timedOut": EventStatus.FAILED,
        "unexpected": EventStatus.FAILED,
        "interrupted": EventStatus.ERROR,
        "error": EventStatus.ERROR,
    }
    return mapping.get(raw_status, EventStatus.ERROR)


def _map_attachment_kind(name: str, content_type: str, path_str: str) -> EvidenceKind:
    lower_name = name.lower()
    lower_ct = content_type.lower()
    lower_path = path_str.lower()
    if "screenshot" in lower_name or lower_ct.startswith("image/"):
        return EvidenceKind.SCREENSHOT
    if "ui_tree" in lower_name or "accessibility" in lower_name:
        return EvidenceKind.ACCESSIBILITY_TREE
    if "trace" in lower_name or lower_path.endswith(".zip"):
        return EvidenceKind.TRACE
    if lower_ct.startswith("text/") or "log" in lower_name:
        return EvidenceKind.LOG
    return EvidenceKind.ARTIFACT


def _extract_error(item: dict[str, Any]) -> ExecutionError | None:
    err_obj = item.get("error")
    if not isinstance(err_obj, dict):
        errors_list = item.get("errors")
        if isinstance(errors_list, list) and errors_list and isinstance(errors_list[0], dict):
            err_obj = errors_list[0]
    if isinstance(err_obj, str) and err_obj:
        return ExecutionError(error_type="MobilewrightTestError", message=err_obj[:500])
    if not isinstance(err_obj, dict):
        return None
    raw_msg = strip_ansi(str(err_obj.get("message") or "Mobilewright test failed")).strip()
    first_line = raw_msg.splitlines()[0] if raw_msg else "Mobilewright test failed"
    raw_stack = err_obj.get("stack")
    stack = strip_ansi(str(raw_stack)) if raw_stack else raw_msg
    return ExecutionError(
        error_type=str(err_obj.get("type") or "MobilewrightTestError"),
        message=first_line[:500] or "Mobilewright test failed",
        stack_trace=stack,
    )


def _attachments_to_evidence(
    attachments: list[Any],
    *,
    base_dir: Path | None,
    artifacts_dir: Path | None = None,
) -> list[EvidenceRef]:
    allowed_roots = tuple(p.resolve() for p in (base_dir, artifacts_dir) if p is not None)
    refs: list[EvidenceRef] = []
    for att in attachments:
        if not isinstance(att, dict):
            continue
        path_raw = att.get("path")
        if not path_raw:
            continue
        raw_att = Path(str(path_raw))
        candidate = raw_att if (raw_att.is_absolute() or base_dir is None) else (base_dir / raw_att)
        try:
            att_path = candidate.resolve()
        except OSError:
            continue
        if allowed_roots and not any(att_path == b or b in att_path.parents for b in allowed_roots):
            continue
        att_name = str(att.get("name") or att_path.name)
        att_ct = str(att.get("contentType") or "application/octet-stream")
        sha256 = compute_file_sha256(att_path) if att_path.is_file() else None
        refs.append(
            EvidenceRef(
                kind=_map_attachment_kind(att_name, att_ct, str(att_path)),
                path=str(att_path),
                media_type=att_ct,
                sha256=sha256,
                description=f"Mobilewright attachment: {att_name}",
            )
        )
    return refs


def normalize_mobilewright_json_report(
    report: dict[str, Any],
    *,
    request: ExecutionRequest,
    root_span: str | None = None,
    engine_name: str = "mobile",
    base_dir: Path | None = None,
    artifacts_dir: Path | None = None,
) -> list[EventSchemaV1]:
    """Normalize Mobilewright TS JSON output (suite tree or flat test list) into EventSchemaV1."""
    resolved_root_span = root_span or new_span_id()
    traceparent = format_traceparent(request.trace_id, resolved_root_span)
    events: list[EventSchemaV1] = []

    if isinstance(report.get("tests"), list) and not report.get("suites"):
        for item in report["tests"]:
            if not isinstance(item, dict):
                continue
            status = _map_status(str(item.get("status") or "error"))
            duration_ms = float(item.get("duration_ms") or item.get("duration") or 0.0)
            started_at = _parse_iso_datetime(item.get("started_at") or item.get("startTime"))
            ended_at = started_at + timedelta(milliseconds=max(0.0, duration_ms))
            device_info = item.get("device_info")
            if not isinstance(device_info, dict):
                device_info = {}
            err = (
                _extract_error(item) if status in {EventStatus.FAILED, EventStatus.ERROR} else None
            )
            refs = _attachments_to_evidence(
                list(item.get("attachments") or []),
                base_dir=base_dir,
                artifacts_dir=artifacts_dir,
            )
            events.append(
                EventSchemaV1(
                    run_id=request.run_id,
                    trace_id=request.trace_id,
                    span_id=new_span_id(),
                    parent_span_id=resolved_root_span,
                    engine_name=engine_name,
                    layer=LayerType.MOBILE,
                    suite_name=str(item.get("suite") or request.suite_name),
                    test_case=str(item.get("name") or item.get("title") or "mobile_test"),
                    status=status,
                    started_at=started_at,
                    ended_at=ended_at,
                    duration_ms=round(max(0.0, duration_ms), 3),
                    environment=request.environment,
                    device_info=device_info,
                    evidence=refs,
                    error=err,
                    tags=[str(t) for t in (item.get("tags") or [])]
                    or ["mobilewright", "ts-bridge"],
                    metadata={"mode": "ts_bridge", "traceparent": traceparent},
                )
            )
        return events

    def _walk_suite(suite: dict[str, Any], parents: list[str]) -> None:
        title = str(suite.get("title") or "").strip()
        suite_file = str(suite.get("file") or "").strip()
        next_parents = [*parents, title] if title else list(parents)

        for spec in suite.get("specs") or []:
            spec_title = str(spec.get("title") or "unnamed_spec")
            spec_file = str(spec.get("file") or suite_file or request.suite_name)
            spec_tags = [str(t).lstrip("@") for t in (spec.get("tags") or []) if t]

            for test_entry in spec.get("tests") or []:
                project_name = str(test_entry.get("projectName") or "").strip()
                test_status = str(test_entry.get("status") or "")
                results = test_entry.get("results") or []
                latest = results[-1] if results else {}
                raw_status = str(
                    latest.get("status") or ("passed" if test_status == "expected" else "failed")
                )
                status = _map_status(raw_status)
                duration_ms = float(latest.get("duration") or 0.0)
                started_at = _parse_iso_datetime(latest.get("startTime"))
                ended_at = started_at + timedelta(milliseconds=max(0.0, duration_ms))

                suite_parts = [p for p in next_parents if p]
                suite_label = (
                    request.suite_name
                    if request.suite_name != "default"
                    else (suite_parts[0] if suite_parts else spec_file)
                )
                case_parts = (
                    [*suite_parts[1:], spec_title] if len(suite_parts) > 1 else [spec_title]
                )
                test_case = (
                    f"{' :: '.join(case_parts)} [{project_name}]"
                    if project_name
                    else " :: ".join(case_parts)
                )
                device_info = test_entry.get("device_info")
                if not isinstance(device_info, dict):
                    device_info = {"profile_name": project_name} if project_name else {}

                err = (
                    _extract_error(latest)
                    if status in {EventStatus.FAILED, EventStatus.ERROR}
                    else None
                )
                refs = _attachments_to_evidence(
                    list(latest.get("attachments") or []),
                    base_dir=base_dir,
                    artifacts_dir=artifacts_dir,
                )
                ev_span_id = new_span_id()
                ev_traceparent = format_traceparent(request.trace_id, ev_span_id)
                events.append(
                    EventSchemaV1(
                        run_id=request.run_id,
                        trace_id=request.trace_id,
                        span_id=ev_span_id,
                        parent_span_id=resolved_root_span,
                        engine_name=engine_name,
                        layer=LayerType.MOBILE,
                        suite_name=suite_label,
                        test_case=test_case,
                        status=status,
                        started_at=started_at,
                        ended_at=ended_at,
                        duration_ms=round(max(0.0, duration_ms), 3),
                        environment=request.environment,
                        device_info=device_info,
                        evidence=refs,
                        error=err,
                        tags=spec_tags or ["mobilewright", "ts-bridge"],
                        metadata={
                            "mode": "ts_bridge",
                            "project_name": project_name or None,
                            "traceparent": ev_traceparent,
                        },
                    )
                )

        for child in suite.get("suites") or []:
            _walk_suite(child, next_parents)

    for root_suite in report.get("suites") or []:
        _walk_suite(root_suite, [])

    return events


def run_mobilewright_ts_bridge(
    opts: MobilewrightEngineOptions,
    request: ExecutionRequest,
    context: EngineContext,
) -> EngineResult:
    """Execute an existing TypeScript Mobilewright suite and normalize its JSON output."""
    project_dir = Path(opts.ts_project_dir).resolve() if opts.ts_project_dir else Path.cwd()
    run_artifacts_dir = context.artifacts_dir / "ts_bridge"
    run_artifacts_dir.mkdir(parents=True, exist_ok=True)
    json_report_path = run_artifacts_dir / "mobilewright-report.json"

    root_span = new_span_id()
    traceparent = format_traceparent(request.trace_id, root_span)

    if opts.ts_command:
        cmd = list(opts.ts_command)
    else:
        npx_bin = shutil.which("npx")
        if npx_bin is None:
            raise RuntimeError("npx was not found on PATH; install Node.js or set ts_command.")
        cmd = [npx_bin, "mobilewright", "test", "--reporter=json"]
        if opts.mobilewright_config:
            cmd.extend(["--config", opts.mobilewright_config])
        if request.test_filters:
            cmd.extend(["--grep", "|".join(request.test_filters)])
        cmd.extend(opts.ts_args)

    env = os.environ.copy()
    env["MOBILEWRIGHT_JSON_OUTPUT_NAME"] = str(json_report_path)
    env["QAMESH_RUN_ID"] = request.run_id
    env["QAMESH_TRACE_ID"] = request.trace_id
    env["TRACEPARENT"] = traceparent
    env["QAMESH_TRACESTATE"] = format_tracestate(request.run_id)

    started_at = datetime.now(UTC)
    rem_timeout = context.remaining_timeout(request.timeout_seconds)
    effective_timeout = (
        max(0.001, rem_timeout) if rem_timeout is not None else request.timeout_seconds
    )
    try:
        proc = run_managed_subprocess(
            cmd,
            cwd=project_dir,
            env=env,
            timeout_seconds=effective_timeout,
            context=context,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        ended_at = datetime.now(UTC)
        log_path = run_artifacts_dir / "ts-bridge-error.log"
        extra_stdout = getattr(exc, "stdout", "") or ""
        extra_stderr = getattr(exc, "stderr", "") or ""
        log_path.write_text(
            redact_text(
                f"Command: {' '.join(cmd)}\nError: {exc}\n"
                f"STDOUT:\n{extra_stdout}\n\nSTDERR:\n{extra_stderr}\n"
            ),
            encoding="utf-8",
        )
        err_event = EventSchemaV1(
            run_id=request.run_id,
            trace_id=request.trace_id,
            span_id=new_span_id(),
            parent_span_id=root_span,
            engine_name="mobile",
            layer=LayerType.MOBILE,
            suite_name=request.suite_name,
            test_case="mobilewright::ts_bridge",
            status=EventStatus.ERROR,
            started_at=started_at,
            ended_at=ended_at,
            environment=request.environment,
            evidence=[
                EvidenceRef(
                    kind=EvidenceKind.LOG,
                    path=str(log_path),
                    media_type="text/plain",
                    sha256=compute_file_sha256(log_path),
                    description="Mobilewright TS bridge execution error log",
                )
            ],
            error=ExecutionError(
                error_type=type(exc).__name__,
                message=redact_text(str(exc)) or type(exc).__name__,
            ),
            tags=["mobilewright", "ts-bridge"],
            metadata={
                "mode": "ts_bridge",
                "traceparent": traceparent,
                "timed_out": isinstance(exc, subprocess.TimeoutExpired),
            },
        )
        context.emit(err_event)
        return EngineResult(
            engine_name="mobile",
            status=RunStatus.ERROR,
            events=[err_event],
            exit_code=2,
            summary={
                "mode": "ts_bridge",
                "command": cmd,
                "error": redact_text(str(exc)),
                "timed_out": isinstance(exc, subprocess.TimeoutExpired),
            },
        )
    ended_at = datetime.now(UTC)

    stdout_path = run_artifacts_dir / "ts-bridge-stdout.log"
    stderr_path = run_artifacts_dir / "ts-bridge-stderr.log"
    stdout_path.write_text(redact_text(proc.stdout), encoding="utf-8")
    stderr_path.write_text(redact_text(proc.stderr), encoding="utf-8")

    report_payload: dict[str, Any] | None = None
    json_parse_error: str | None = None
    if json_report_path.is_file():
        try:
            parsed_report = json.loads(json_report_path.read_text(encoding="utf-8"))
            if isinstance(parsed_report, dict):
                report_payload = parsed_report
        except json.JSONDecodeError as exc:
            json_parse_error = (
                f"Malformed Mobilewright JSON report ({json_report_path.name}): {exc}"
            )
    elif proc.stdout.strip().startswith("{"):
        try:
            parsed_stdout = json.loads(proc.stdout)
            if isinstance(parsed_stdout, dict):
                report_payload = parsed_stdout
        except json.JSONDecodeError:
            report_payload = None

    events: list[EventSchemaV1] = []
    if report_payload is not None:
        events = normalize_mobilewright_json_report(
            report_payload,
            request=request,
            root_span=root_span,
            engine_name="mobile",
            base_dir=project_dir,
            artifacts_dir=run_artifacts_dir,
        )

    if not events:
        if json_parse_error is not None:
            status = EventStatus.ERROR
            err = ExecutionError(
                error_type="MobilewrightReportParseError",
                message=json_parse_error,
                stack_trace=redact_text(proc.stderr or proc.stdout)[-4000:] or None,
            )
        else:
            status = EventStatus.PASSED if proc.returncode == 0 else EventStatus.ERROR
            err = (
                None
                if status == EventStatus.PASSED
                else ExecutionError(
                    error_type="MobilewrightBridgeError",
                    message=f"Mobilewright TS bridge exited with code {proc.returncode}",
                    stack_trace=redact_text(proc.stderr or proc.stdout)[-4000:] or None,
                )
            )
        events = [
            EventSchemaV1(
                run_id=request.run_id,
                trace_id=request.trace_id,
                span_id=new_span_id(),
                parent_span_id=root_span,
                engine_name="mobile",
                layer=LayerType.MOBILE,
                suite_name=request.suite_name,
                test_case="mobilewright_ts_suite",
                status=status,
                started_at=started_at,
                ended_at=ended_at,
                environment=request.environment,
                evidence=[
                    EvidenceRef(
                        kind=EvidenceKind.LOG,
                        path=str(stdout_path),
                        media_type="text/plain",
                        sha256=compute_file_sha256(stdout_path),
                        description="Mobilewright TS bridge stdout",
                    )
                ],
                error=err,
                tags=["mobilewright", "ts-bridge"],
                metadata={"mode": "ts_bridge", "returncode": proc.returncode},
            )
        ]

    for ev in events:
        context.emit(ev)

    if any(e.status == EventStatus.ERROR for e in events):
        run_status = RunStatus.ERROR
        exit_code = 2
    elif any(e.status == EventStatus.FAILED for e in events) or proc.returncode != 0:
        run_status = RunStatus.FAILED
        exit_code = 1
    else:
        run_status = RunStatus.PASSED
        exit_code = 0

    return EngineResult(
        engine_name="mobile",
        status=run_status,
        events=events,
        exit_code=exit_code,
        summary={
            "mode": "ts_bridge",
            "command": cmd,
            "returncode": proc.returncode,
            "events": len(events),
        },
    )
