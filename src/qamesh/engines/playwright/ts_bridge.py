"""TypeScript / Node Playwright suite bridge and JSON report normalizer."""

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
    TRACESTATE_HEADER,
    format_traceparent,
    format_tracestate,
)
from qamesh.core.execution.context import compute_file_sha256
from qamesh.core.execution.subprocess_utils import run_managed_subprocess
from qamesh.engines.playwright.models import PlaywrightEngineOptions

_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[mGKHF]")


def strip_ansi(text: str) -> str:
    """Remove ANSI color escape sequences from Playwright CLI output."""
    return _ANSI_ESCAPE_RE.sub("", text)


def _map_attachment_kind(name: str, content_type: str, path_str: str) -> EvidenceKind:
    lower_name = name.lower()
    lower_ct = content_type.lower()
    lower_path = path_str.lower()
    if "screenshot" in lower_name or lower_ct.startswith("image/"):
        return EvidenceKind.SCREENSHOT
    if "trace" in lower_name or lower_path.endswith("trace.zip"):
        return EvidenceKind.TRACE
    if "har" in lower_ct or "network" in lower_name:
        return EvidenceKind.NETWORK
    if lower_ct.startswith("text/") or "log" in lower_name:
        return EvidenceKind.LOG
    return EvidenceKind.ARTIFACT


def _map_playwright_status(raw_status: str) -> EventStatus:
    mapping = {
        "passed": EventStatus.PASSED,
        "expected": EventStatus.PASSED,
        "skipped": EventStatus.SKIPPED,
        "failed": EventStatus.FAILED,
        "timedOut": EventStatus.FAILED,
        "interrupted": EventStatus.ERROR,
        "unexpected": EventStatus.FAILED,
    }
    return mapping.get(raw_status, EventStatus.ERROR)


def _parse_iso_datetime(value: str | None) -> datetime:
    if not value:
        return datetime.now(UTC)
    cleaned = value.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(cleaned)
    except ValueError:
        return datetime.now(UTC)
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _extract_error(result_item: dict[str, Any]) -> ExecutionError | None:
    err_obj = result_item.get("error")
    if not isinstance(err_obj, dict):
        errors_list = result_item.get("errors")
        if isinstance(errors_list, list) and errors_list and isinstance(errors_list[0], dict):
            err_obj = errors_list[0]
    if not isinstance(err_obj, dict):
        return None

    raw_msg = strip_ansi(str(err_obj.get("message") or "Playwright test failed")).strip()
    first_line = raw_msg.splitlines()[0] if raw_msg else "Playwright test failed"
    raw_stack = err_obj.get("stack")
    stack = strip_ansi(str(raw_stack)) if raw_stack else raw_msg
    return ExecutionError(
        error_type="PlaywrightTestError",
        message=first_line[:500] or "Playwright test failed",
        stack_trace=stack,
    )


def normalize_playwright_json_report(
    report: dict[str, Any],
    *,
    request: ExecutionRequest,
    root_span: str | None = None,
    engine_name: str = "playwright",
    base_dir: Path | None = None,
    artifacts_dir: Path | None = None,
) -> list[EventSchemaV1]:
    """Convert Playwright's official JSON reporter structure into EventSchemaV1 events."""
    resolved_root_span = root_span or new_span_id()
    traceparent = format_traceparent(request.trace_id, resolved_root_span)
    events: list[EventSchemaV1] = []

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
                test_status_summary = str(test_entry.get("status") or "")
                results = test_entry.get("results") or []

                latest = results[-1] if results else {}
                raw_result_status = str(
                    latest.get("status")
                    or ("passed" if test_status_summary == "expected" else "failed")
                )
                status = _map_playwright_status(raw_result_status)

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
                if project_name:
                    test_case = f"{' :: '.join(case_parts)} [{project_name}]"
                else:
                    test_case = " :: ".join(case_parts)

                allowed_att_roots = tuple(
                    p.resolve() for p in (base_dir, artifacts_dir) if p is not None
                )
                evidence_refs: list[EvidenceRef] = []
                for att in latest.get("attachments") or []:
                    att_path_raw = att.get("path")
                    if not att_path_raw:
                        continue
                    raw_att = Path(str(att_path_raw))
                    candidate_att = (
                        raw_att
                        if (raw_att.is_absolute() or base_dir is None)
                        else (base_dir / raw_att)
                    )
                    try:
                        att_path = candidate_att.resolve()
                    except OSError:
                        continue
                    if allowed_att_roots and not any(
                        att_path == b or b in att_path.parents for b in allowed_att_roots
                    ):
                        continue
                    att_name = str(att.get("name") or att_path.name)
                    att_ct = str(att.get("contentType") or "application/octet-stream")
                    sha256 = compute_file_sha256(att_path) if att_path.is_file() else None
                    evidence_refs.append(
                        EvidenceRef(
                            kind=_map_attachment_kind(att_name, att_ct, str(att_path)),
                            path=str(att_path),
                            media_type=att_ct,
                            sha256=sha256,
                            description=f"Playwright attachment '{att_name}'",
                        )
                    )

                error_obj = (
                    _extract_error(latest)
                    if status in (EventStatus.FAILED, EventStatus.ERROR)
                    else None
                )
                retries = max(0, len(results) - 1)
                tag_set: set[str] = {engine_name, "web", "ts_bridge", *spec_tags}
                if test_status_summary == "flaky":
                    tag_set.add("flaky")
                if project_name:
                    tag_set.add(f"project:{project_name}")
                tags = sorted(tag_set)
                span_id = new_span_id()
                ev_traceparent = format_traceparent(request.trace_id, span_id)
                events.append(
                    EventSchemaV1(
                        run_id=request.run_id,
                        trace_id=request.trace_id,
                        span_id=span_id,
                        parent_span_id=resolved_root_span,
                        engine_name=engine_name,
                        layer=LayerType.WEB,
                        suite_name=suite_label,
                        test_case=test_case,
                        status=status,
                        started_at=started_at,
                        ended_at=ended_at,
                        duration_ms=round(max(0.0, duration_ms), 3),
                        environment=request.environment,
                        device_info={"browser_project": project_name} if project_name else {},
                        metrics={
                            "duration_ms": round(max(0.0, duration_ms), 3),
                            "retries": float(retries),
                        },
                        evidence=evidence_refs,
                        error=error_obj,
                        tags=tags,
                        metadata={
                            "mode": "ts_bridge",
                            "file": spec_file,
                            "traceparent": ev_traceparent,
                            "bridge_traceparent": traceparent,
                        },
                    )
                )

        for child in suite.get("suites") or []:
            _walk_suite(child, next_parents)

    for top_suite in report.get("suites") or []:
        _walk_suite(top_suite, [])

    for err in report.get("errors") or []:
        msg = strip_ansi(str(err.get("message") or "Playwright runner error")).strip()
        events.append(
            EventSchemaV1(
                run_id=request.run_id,
                trace_id=request.trace_id,
                span_id=new_span_id(),
                parent_span_id=resolved_root_span,
                engine_name=engine_name,
                layer=LayerType.WEB,
                suite_name=request.suite_name,
                test_case="playwright::runner_error",
                status=EventStatus.ERROR,
                environment=request.environment,
                error=ExecutionError(
                    error_type="PlaywrightRunnerError",
                    message=msg.splitlines()[0][:500] if msg else "Playwright runner error",
                    stack_trace=strip_ansi(str(err.get("stack") or msg)),
                ),
                tags=[engine_name, "web", "ts_bridge"],
                metadata={"mode": "ts_bridge", "traceparent": traceparent},
            )
        )

    return events


def _resolve_ts_command(base_cmd: list[str]) -> list[str]:
    executable = base_cmd[0]
    resolved = shutil.which(executable)
    if resolved is not None:
        return [resolved, *base_cmd[1:]]
    return list(base_cmd)


def _extract_json_payload(report_path: Path, stdout_text: str) -> dict[str, Any] | None:
    if report_path.is_file():
        try:
            loaded = json.loads(report_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                return loaded
        except json.JSONDecodeError:
            pass

    start = stdout_text.find("{")
    end = stdout_text.rfind("}")
    if start != -1 and end > start:
        try:
            loaded = json.loads(stdout_text[start : end + 1])
            if isinstance(loaded, dict):
                return loaded
        except json.JSONDecodeError:
            pass
    return None


def run_playwright_ts_bridge(
    opts: PlaywrightEngineOptions,
    request: ExecutionRequest,
    context: EngineContext,
) -> EngineResult:
    """Execute an existing Playwright JS/TS suite via subprocess and normalize JSON results."""
    project_dir = Path(opts.ts_project_dir).resolve() if opts.ts_project_dir else Path.cwd()
    report_path = context.artifacts_dir / "playwright-ts-report.json"
    root_span = new_span_id()
    traceparent = format_traceparent(request.trace_id, root_span)

    base_cmd = list(opts.ts_command) if opts.ts_command else ["npx", "playwright", "test"]
    cmd = _resolve_ts_command(base_cmd)
    if "--reporter=json" not in cmd and "--reporter" not in cmd:
        cmd.append("--reporter=json")
    if opts.playwright_config:
        cmd.extend(["--config", opts.playwright_config])
    for proj in opts.ts_projects:
        cmd.extend(["--project", proj])
    if opts.ts_workers is not None:
        cmd.extend(["--workers", str(opts.ts_workers)])
    if request.test_filters:
        cmd.extend(["--grep", "|".join(request.test_filters)])
    cmd.extend(opts.ts_args)

    env = os.environ.copy()
    env.update(
        {
            "PLAYWRIGHT_JSON_OUTPUT_NAME": str(report_path),
            "QAMESH_RUN_ID": request.run_id,
            "QAMESH_TRACE_ID": request.trace_id,
            "QAMESH_PARENT_SPAN_ID": root_span,
            "TRACEPARENT": traceparent,
            TRACESTATE_HEADER.upper(): format_tracestate(request.run_id),
            "CI": env.get("CI", "1"),
        }
    )

    rem_timeout = context.remaining_timeout(request.timeout_seconds)
    effective_timeout = (
        max(0.001, rem_timeout) if rem_timeout is not None else request.timeout_seconds
    )
    try:
        completed = run_managed_subprocess(
            cmd,
            cwd=project_dir,
            env=env,
            timeout_seconds=effective_timeout,
            context=context,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        log_path = context.artifacts_dir / "playwright-ts-error.log"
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
            engine_name="playwright",
            layer=LayerType.WEB,
            suite_name=request.suite_name,
            test_case="playwright::ts_bridge",
            status=EventStatus.ERROR,
            environment=request.environment,
            evidence=[
                EvidenceRef(
                    kind=EvidenceKind.LOG,
                    path=str(log_path),
                    media_type="text/plain",
                    sha256=compute_file_sha256(log_path),
                    description="Playwright TS bridge execution error log",
                )
            ],
            error=ExecutionError(
                error_type=type(exc).__name__,
                message=redact_text(str(exc)) or f"{type(exc).__name__}",
            ),
            tags=["playwright", "web", "ts_bridge"],
            metadata={"mode": "ts_bridge", "traceparent": traceparent},
        )
        context.emit(err_event)
        return EngineResult(
            engine_name="playwright",
            status=RunStatus.ERROR,
            events=[err_event],
            exit_code=2,
            summary={"mode": "ts_bridge", "error": redact_text(str(exc))},
        )

    payload = _extract_json_payload(report_path, completed.stdout)
    events: list[EventSchemaV1] = []
    if payload is not None:
        events = normalize_playwright_json_report(
            payload,
            request=request,
            root_span=root_span,
            engine_name="playwright",
            base_dir=project_dir,
            artifacts_dir=context.artifacts_dir,
        )
        for ev in events:
            context.emit(ev)

    if not events:
        log_path = context.artifacts_dir / "playwright-ts-output.log"
        log_path.write_text(
            redact_text(
                f"EXIT CODE: {completed.returncode}\nCMD: {' '.join(cmd)}\n"
                f"STDOUT:\n{completed.stdout}\nSTDERR:\n{completed.stderr}\n"
            ),
            encoding="utf-8",
        )
        err_event = EventSchemaV1(
            run_id=request.run_id,
            trace_id=request.trace_id,
            span_id=new_span_id(),
            parent_span_id=root_span,
            engine_name="playwright",
            layer=LayerType.WEB,
            suite_name=request.suite_name,
            test_case="playwright::ts_bridge",
            status=EventStatus.ERROR,
            environment=request.environment,
            evidence=[
                EvidenceRef(
                    kind=EvidenceKind.LOG,
                    path=str(log_path),
                    media_type="text/plain",
                    sha256=compute_file_sha256(log_path),
                    description="Playwright TS bridge output log",
                )
            ],
            error=ExecutionError(
                error_type="PlaywrightBridgeError",
                message=(
                    f"Playwright TS runner exited with code {completed.returncode} "
                    "and produced no test events"
                ),
                stack_trace=strip_ansi(completed.stderr or completed.stdout),
            ),
            tags=["playwright", "web", "ts_bridge"],
            metadata={"mode": "ts_bridge", "traceparent": traceparent},
        )
        context.emit(err_event)
        events = [err_event]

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
        engine_name="playwright",
        status=run_status,
        events=events,
        exit_code=exit_code,
        summary={
            "mode": "ts_bridge",
            "returncode": completed.returncode,
            "executed": len(events),
        },
    )
