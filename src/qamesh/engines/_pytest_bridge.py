"""Shared managed pytest subprocess runner normalizing results into EventSchemaV1."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import UTC, datetime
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
from qamesh.core.execution.context import compute_file_sha256
from qamesh.core.execution.subprocess_utils import run_managed_subprocess


def _resolve_pytest_workdir(
    pytest_paths: list[str], pytest_args: list[str]
) -> tuple[Path, list[str]]:
    """Determine safe working directory and --rootdir/--confcutdir for external pytest paths."""
    cwd = Path.cwd().resolve()
    resolved_dirs: list[Path] = []
    for raw in pytest_paths:
        path_part = raw.split("::", maxsplit=1)[0]
        candidate = Path(path_part)
        if not candidate.is_absolute():
            candidate = cwd / candidate
        candidate = candidate.resolve()
        resolved_dirs.append(candidate if candidate.is_dir() else candidate.parent)

    if not resolved_dirs:
        return cwd, []

    all_within_cwd = all(p == cwd or cwd in p.parents for p in resolved_dirs)
    if all_within_cwd:
        return cwd, []

    try:
        common = Path(os.path.commonpath([str(p) for p in resolved_dirs])).resolve()
    except ValueError:
        common = resolved_dirs[0]

    extra_args: list[str] = []
    if not any(arg == "--rootdir" or arg.startswith("--rootdir=") for arg in pytest_args):
        extra_args.extend(["--rootdir", str(common)])
    if not any(arg == "--confcutdir" or arg.startswith("--confcutdir=") for arg in pytest_args):
        extra_args.extend(["--confcutdir", str(common)])
    return common, extra_args


_STATUS_MAP: dict[str, EventStatus] = {
    "passed": EventStatus.PASSED,
    "failed": EventStatus.FAILED,
    "skipped": EventStatus.SKIPPED,
    "error": EventStatus.ERROR,
    "warn": EventStatus.WARN,
}


def run_pytest_suite(
    *,
    engine_name: str,
    layer: LayerType,
    request: ExecutionRequest,
    context: EngineContext,
    pytest_paths: list[str],
    pytest_args: list[str],
    base_url: str | None = None,
    auto_inject_traceparent: bool = True,
    extra_env: dict[str, str] | None = None,
    extra_tags: list[str] | None = None,
) -> EngineResult:
    """Invoke pytest in a clean subprocess with QAMesh's trace plugin and normalize events."""
    report_path = context.artifacts_dir / "pytest-report.json"
    root_span = new_span_id()
    workdir, rootdir_args = _resolve_pytest_workdir(pytest_paths, pytest_args)

    cmd: list[str] = [
        sys.executable,
        "-m",
        "pytest",
        "-p",
        "qamesh.engines.pytest_plugin",
        *rootdir_args,
        *pytest_paths,
        *pytest_args,
    ]
    if request.test_filters:
        expr = " or ".join(request.test_filters)
        cmd.extend(["-k", expr])

    env = os.environ.copy()
    env.update(
        {
            "QAMESH_REPORT_PATH": str(report_path),
            "QAMESH_RUN_ID": request.run_id,
            "QAMESH_TRACE_ID": request.trace_id,
            "QAMESH_PARENT_SPAN_ID": root_span,
            "QAMESH_ARTIFACTS_DIR": str(context.artifacts_dir),
            "QAMESH_AUTO_TRACEPARENT": "1" if auto_inject_traceparent else "0",
        }
    )
    if base_url:
        env["QAMESH_BASE_URL"] = base_url
    if extra_env:
        env.update(extra_env)

    rem_timeout = context.remaining_timeout(request.timeout_seconds)
    effective_timeout = (
        max(0.001, rem_timeout) if rem_timeout is not None else request.timeout_seconds
    )
    try:
        completed = run_managed_subprocess(
            cmd,
            cwd=workdir,
            env=env,
            timeout_seconds=effective_timeout,
            context=context,
        )
    except subprocess.TimeoutExpired as exc:
        timeout_log = context.artifacts_dir / "pytest-timeout.log"
        timeout_log.write_text(
            redact_text(
                f"Command timed out after {effective_timeout}s: {' '.join(cmd)}\n"
                f"STDOUT:\n{exc.stdout or ''}\nSTDERR:\n{exc.stderr or ''}\n"
            ),
            encoding="utf-8",
        )
        timeout_event = EventSchemaV1(
            run_id=request.run_id,
            trace_id=request.trace_id,
            span_id=new_span_id(),
            parent_span_id=root_span,
            engine_name=engine_name,
            layer=layer,
            suite_name=request.suite_name,
            test_case="pytest::timeout",
            status=EventStatus.ERROR,
            environment=request.environment,
            evidence=[
                EvidenceRef(
                    kind=EvidenceKind.LOG,
                    path=str(timeout_log),
                    media_type="text/plain",
                    sha256=compute_file_sha256(timeout_log),
                    description="Pytest subprocess timeout log",
                )
            ],
            error=ExecutionError(
                error_type="TimeoutExpired",
                message=f"Pytest execution exceeded {effective_timeout}s",
            ),
            tags=sorted({engine_name, "pytest", *(extra_tags or [])}),
        )
        context.emit(timeout_event)
        return EngineResult(
            engine_name=engine_name,
            status=RunStatus.ERROR,
            events=[timeout_event],
            exit_code=2,
            summary={"mode": "pytest", "timed_out": True},
        )

    events: list[EventSchemaV1] = []
    if report_path.is_file():
        try:
            report_data: dict[str, Any] = json.loads(report_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            corrupt_log = context.artifacts_dir / "pytest-output.log"
            corrupt_log.write_text(
                redact_text(
                    f"Malformed pytest report JSON ({exc})\nEXIT CODE: {completed.returncode}\n"
                    f"STDOUT:\n{completed.stdout}\nSTDERR:\n{completed.stderr}\n"
                ),
                encoding="utf-8",
            )
            err_ev = EventSchemaV1(
                run_id=request.run_id,
                trace_id=request.trace_id,
                span_id=new_span_id(),
                parent_span_id=root_span,
                engine_name=engine_name,
                layer=layer,
                suite_name=request.suite_name,
                test_case="pytest::report_parse",
                status=EventStatus.ERROR,
                environment=request.environment,
                evidence=[
                    EvidenceRef(
                        kind=EvidenceKind.LOG,
                        path=str(corrupt_log),
                        media_type="text/plain",
                        sha256=compute_file_sha256(corrupt_log),
                        description="Pytest malformed JSON report diagnostic log",
                    )
                ],
                error=ExecutionError(
                    error_type="PytestReportParseError",
                    message=f"Malformed pytest JSON report: {exc}",
                ),
                tags=sorted({engine_name, "pytest", *(extra_tags or [])}),
            )
            context.emit(err_ev)
            return EngineResult(
                engine_name=engine_name,
                status=RunStatus.ERROR,
                events=[err_ev],
                exit_code=2,
                summary={"mode": "pytest", "error": str(exc)},
            )
        for err_item in report_data.get("session_errors", []):
            nodeid = str(err_item.get("nodeid", "<collection>"))
            msg = str(err_item.get("message", "Pytest collection error"))
            ev = EventSchemaV1(
                run_id=request.run_id,
                trace_id=request.trace_id,
                span_id=new_span_id(),
                parent_span_id=root_span,
                engine_name=engine_name,
                layer=layer,
                suite_name=request.suite_name,
                test_case=nodeid,
                status=EventStatus.ERROR,
                environment=request.environment,
                error=ExecutionError(
                    error_type="PytestCollectionError",
                    message=msg.splitlines()[0][:300] if msg else "Pytest collection error",
                    stack_trace=msg,
                ),
                tags=sorted({engine_name, "pytest", *(extra_tags or [])}),
            )
            context.emit(ev)
            events.append(ev)

        for item in report_data.get("tests", []):
            nodeid = str(item.get("nodeid", "unknown_test"))
            file_part = nodeid.split("::", maxsplit=1)[0]
            suite_name = request.suite_name if request.suite_name != "default" else file_part
            status = _STATUS_MAP.get(str(item.get("status", "error")), EventStatus.ERROR)
            started_at = datetime.fromisoformat(str(item["started_at"]))
            ended_at = datetime.fromisoformat(str(item["ended_at"]))
            if ended_at < started_at:
                ended_at = started_at

            evidence_refs: list[EvidenceRef] = []
            allowed_ref_bases = (workdir.resolve(), context.artifacts_dir.resolve())
            for raw_ref in item.get("evidence", []):
                raw_path_obj = Path(str(raw_ref["path"]))
                candidate_ref = (
                    raw_path_obj if raw_path_obj.is_absolute() else (workdir / raw_path_obj)
                )
                try:
                    ref_path = candidate_ref.resolve()
                except OSError:
                    continue
                if not any(ref_path == b or b in ref_path.parents for b in allowed_ref_bases):
                    continue
                sha256 = raw_ref.get("sha256")
                if not sha256 and ref_path.is_file():
                    sha256 = compute_file_sha256(ref_path)
                evidence_refs.append(
                    EvidenceRef(
                        kind=EvidenceKind(str(raw_ref["kind"])),
                        path=str(ref_path),
                        media_type=str(raw_ref.get("media_type", "application/octet-stream")),
                        sha256=sha256,
                        description=raw_ref.get("description"),
                    )
                )

            error_obj: ExecutionError | None = None
            if status in (EventStatus.FAILED, EventStatus.ERROR):
                err_msg = str(item.get("error_message") or "Test failed").strip()
                error_obj = ExecutionError(
                    error_type=str(item.get("error_type") or "AssertionError"),
                    message=err_msg or "Test failed",
                    stack_trace=item.get("stack_trace"),
                )

            metrics = {
                str(k): float(v)
                for k, v in (item.get("metrics") or {}).items()
                if isinstance(v, (int, float))
            }
            metadata: dict[str, Any] = {
                "mode": "pytest",
                "traceparent": item.get("traceparent"),
            }
            if correlated := item.get("correlated_traceparents"):
                metadata["correlated_traceparents"] = correlated

            ev = EventSchemaV1(
                run_id=request.run_id,
                trace_id=request.trace_id,
                span_id=str(item.get("span_id") or new_span_id()),
                parent_span_id=root_span,
                engine_name=engine_name,
                layer=layer,
                suite_name=suite_name,
                test_case=nodeid,
                status=status,
                started_at=started_at,
                ended_at=ended_at,
                duration_ms=float(item.get("duration_ms", 0.0)),
                environment=request.environment,
                metrics=metrics,
                evidence=evidence_refs,
                error=error_obj,
                tags=sorted({engine_name, "pytest", *(extra_tags or []), *item.get("tags", [])}),
                metadata=metadata,
            )
            context.emit(ev)
            events.append(ev)

    if not events:
        stdout_log = context.artifacts_dir / "pytest-output.log"
        stdout_log.write_text(
            redact_text(
                f"EXIT CODE: {completed.returncode}\nSTDOUT:\n{completed.stdout}\n"
                f"STDERR:\n{completed.stderr}\n"
            ),
            encoding="utf-8",
        )
        # pytest exit code 5 means 0 tests collected (e.g. strict filter); report cleanly
        if completed.returncode == 5 and request.test_filters:
            status = EventStatus.SKIPPED
            err = None
        else:
            status = EventStatus.ERROR
            err = ExecutionError(
                error_type="PytestExecutionError",
                message=(
                    f"Pytest exited with code {completed.returncode} without emitting test events"
                ),
                stack_trace="\n".join(
                    part for part in (completed.stdout.strip(), completed.stderr.strip()) if part
                ),
            )
        fallback_event = EventSchemaV1(
            run_id=request.run_id,
            trace_id=request.trace_id,
            span_id=new_span_id(),
            parent_span_id=root_span,
            engine_name=engine_name,
            layer=layer,
            suite_name=request.suite_name,
            test_case="pytest::session",
            status=status,
            started_at=datetime.now(UTC),
            ended_at=datetime.now(UTC),
            environment=request.environment,
            evidence=[
                EvidenceRef(
                    kind=EvidenceKind.LOG,
                    path=str(stdout_log),
                    media_type="text/plain",
                    sha256=compute_file_sha256(stdout_log),
                    description="Pytest invocation output log",
                )
            ],
            error=err,
            tags=sorted({engine_name, "pytest", *(extra_tags or [])}),
        )
        context.emit(fallback_event)
        events.append(fallback_event)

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
        engine_name=engine_name,
        status=run_status,
        events=events,
        exit_code=exit_code,
        summary={
            "mode": "pytest",
            "pytest_exit_code": completed.returncode,
            "executed": len(events),
        },
    )
