"""Run language-specific suites and normalize their JUnit XML output."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from qamesh.core.config import redact_text
from qamesh.core.contracts.engine import (
    EngineCapability,
    EngineContext,
    EngineMetadata,
    EngineResult,
    ExecutionRequest,
)
from qamesh.core.events import (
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
from qamesh.core.execution.locks import hold_session_lock
from qamesh.core.execution.subprocess_utils import run_managed_subprocess
from qamesh.core.importers.base import ImportContext, ImportErrorBase, event_id_for
from qamesh.core.importers.junit import JUnitImporter


class ExternalJUnitSuiteOptions(BaseModel):
    """Configuration for a language-specific suite that emits JUnit XML."""

    model_config = ConfigDict(extra="forbid")

    command: list[str] = Field(min_length=1)
    report_globs: list[str] = Field(min_length=1)
    working_dir: str = "."
    device_info: dict[str, Any] = Field(default_factory=dict[str, Any])
    max_report_size_mb: int = Field(default=50, ge=1, le=200)

    @field_validator("command")
    @classmethod
    def _validate_command(cls, command: list[str]) -> list[str]:
        if not command or any(not item.strip() for item in command):
            raise ValueError("command must contain non-empty executable and argument strings")
        return command

    @field_validator("report_globs")
    @classmethod
    def _validate_report_globs(cls, patterns: list[str]) -> list[str]:
        if not patterns or any(not item.strip() for item in patterns):
            raise ValueError("report_globs must contain at least one non-empty pattern")
        if any(Path(item).is_absolute() for item in patterns):
            raise ValueError("report_globs must be relative to working_dir")
        return patterns


def _contained_report_paths(working_dir: Path, patterns: list[str]) -> list[Path]:
    matches: set[Path] = set()
    for pattern in patterns:
        for candidate in working_dir.glob(pattern):
            try:
                resolved = candidate.resolve(strict=True)
            except OSError as exc:
                raise ImportErrorBase(
                    f"Cannot resolve JUnit report path {candidate}: {exc}"
                ) from exc
            if candidate.is_symlink():
                raise ImportErrorBase(f"JUnit report symlinks are not allowed: {candidate}")
            if resolved != working_dir and working_dir not in resolved.parents:
                raise ImportErrorBase(f"JUnit report path escapes working_dir: {candidate}")
            if resolved.is_file():
                matches.add(resolved)
    return sorted(matches, key=lambda item: item.as_posix().casefold())


def _report_signature(path: Path) -> tuple[int, int, int, int]:
    stat = path.stat()
    return (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino)


def _snapshot_report_files(
    working_dir: Path,
    patterns: list[str],
) -> dict[Path, tuple[int, int, int, int]]:
    return {
        path: _report_signature(path) for path in _contained_report_paths(working_dir, patterns)
    }


def _reports_changed_during_run(
    working_dir: Path,
    patterns: list[str],
    before: dict[Path, tuple[int, int, int, int]],
) -> list[Path]:
    return [
        path
        for path in _contained_report_paths(working_dir, patterns)
        if before.get(path) != _report_signature(path)
    ]


def _write_runner_log(
    *,
    context: EngineContext,
    engine_name: str,
    stdout: str,
    stderr: str,
) -> Path | None:
    content = "\n".join(part.strip() for part in (stdout, stderr) if part and part.strip())
    if not content:
        return None
    path = context.artifacts_dir / engine_name / "runner.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(redact_text(content)[:200_000], encoding="utf-8")
    return path


def _runner_error_event(
    *,
    context: EngineContext,
    request: ExecutionRequest,
    engine_name: str,
    layer: LayerType,
    error_type: str,
    message: str,
    log_path: Path | None,
) -> EventSchemaV1:
    evidence: list[EvidenceRef] = []
    if log_path is not None:
        evidence.append(
            EvidenceRef(
                kind=EvidenceKind.LOG,
                path=str(log_path),
                media_type="text/plain",
                sha256=compute_file_sha256(log_path),
                description=f"{engine_name} suite runner output",
            )
        )
    return EventSchemaV1(
        event_id=event_id_for(
            run_id=request.run_id,
            format_name=engine_name,
            suite_name=request.suite_name,
            classname=engine_name,
            name="runner",
            attempt_index=1,
        ),
        run_id=request.run_id,
        trace_id=request.trace_id,
        span_id=new_span_id(),
        engine_name=engine_name,
        layer=layer,
        suite_name=request.suite_name,
        test_case=f"{engine_name}::runner",
        status=EventStatus.ERROR,
        environment=request.environment,
        evidence=evidence,
        error=ExecutionError(error_type=error_type, message=redact_text(message)[:1000]),
        tags=[engine_name, "external-suite"],
        metadata={"runner": engine_name},
    )


def run_external_junit_suite(
    *,
    engine_name: str,
    layer: LayerType,
    request: ExecutionRequest,
    context: EngineContext,
) -> EngineResult:
    """Execute a configured argv and import its bounded JUnit reports into QAMesh."""
    opts = ExternalJUnitSuiteOptions.model_validate(request.options)
    working_dir = Path(opts.working_dir).expanduser()
    if not working_dir.is_absolute():
        working_dir = Path.cwd() / working_dir
    working_dir = working_dir.resolve()
    if not working_dir.is_dir():
        raise ValueError(f"External suite working_dir is not a directory: {working_dir}")

    env = os.environ.copy()
    env.update(
        {
            "QAMESH_RUN_ID": request.run_id,
            "QAMESH_TRACE_ID": request.trace_id,
            "QAMESH_SUITE_NAME": request.suite_name,
            "QAMESH_ENVIRONMENT": request.environment,
            "QAMESH_ARTIFACTS_DIR": str(context.artifacts_dir.resolve()),
            "QAMESH_ENGINE": engine_name,
            "QAMESH_TEST_FILTERS": json.dumps(request.test_filters),
        }
    )
    try:
        report_snapshot = _snapshot_report_files(working_dir, opts.report_globs)
    except (ImportErrorBase, OSError) as exc:
        event = _runner_error_event(
            context=context,
            request=request,
            engine_name=engine_name,
            layer=layer,
            error_type="JUnitReportInvalid",
            message=str(exc),
            log_path=None,
        )
        context.emit(event)
        return EngineResult(
            engine_name=engine_name,
            status=RunStatus.ERROR,
            events=[event],
            exit_code=2,
            summary={"mode": "external_junit", "report_error": True},
        )

    lock_resource = f"external-suite:{working_dir}"
    with hold_session_lock(context.session_locks, lock_resource, context.run_id):
        try:
            completed = run_managed_subprocess(
                opts.command,
                cwd=working_dir,
                env=env,
                timeout_seconds=request.timeout_seconds,
                context=context,
            )
        except subprocess.TimeoutExpired as exc:
            stdout = (
                exc.stdout.decode(errors="replace")
                if isinstance(exc.stdout, bytes)
                else (exc.stdout or "")
            )
            stderr = (
                exc.stderr.decode(errors="replace")
                if isinstance(exc.stderr, bytes)
                else (exc.stderr or "")
            )
            log_path = _write_runner_log(
                context=context,
                engine_name=engine_name,
                stdout=stdout,
                stderr=stderr,
            )
            event = _runner_error_event(
                context=context,
                request=request,
                engine_name=engine_name,
                layer=layer,
                error_type="ExternalSuiteTimeout",
                message=f"Suite command exceeded {request.timeout_seconds} seconds",
                log_path=log_path,
            )
            context.emit(event)
            return EngineResult(
                engine_name=engine_name,
                status=RunStatus.ERROR,
                events=[event],
                exit_code=2,
                summary={"mode": "external_junit", "timed_out": True},
            )
        except OSError as exc:
            event = _runner_error_event(
                context=context,
                request=request,
                engine_name=engine_name,
                layer=layer,
                error_type="ExternalSuiteStartError",
                message=f"Could not start suite command '{opts.command[0]}': {exc}",
                log_path=None,
            )
            context.emit(event)
            return EngineResult(
                engine_name=engine_name,
                status=RunStatus.ERROR,
                events=[event],
                exit_code=2,
                summary={"mode": "external_junit", "start_error": True},
            )

        reports: list[Path] = []
        try:
            reports = _reports_changed_during_run(
                working_dir,
                opts.report_globs,
                report_snapshot,
            )
            if not reports:
                log_path = _write_runner_log(
                    context=context,
                    engine_name=engine_name,
                    stdout=completed.stdout,
                    stderr=completed.stderr,
                )
                event = _runner_error_event(
                    context=context,
                    request=request,
                    engine_name=engine_name,
                    layer=layer,
                    error_type="JUnitReportMissing",
                    message=(
                        f"Command completed with exit code {completed.returncode}, but no "
                        "new or updated JUnit files matched report_globs"
                    ),
                    log_path=log_path,
                )
                events = [event]
            else:
                import_context = ImportContext(
                    run_id=request.run_id,
                    trace_id=request.trace_id,
                    project_name=context.project_name,
                    environment=request.environment,
                    suite_name=request.suite_name,
                    engine_name=engine_name,
                    layer=layer,
                    device_info=opts.device_info,
                    max_file_size=opts.max_report_size_mb * 1024 * 1024,
                )
                importer = JUnitImporter()
                events = [
                    event
                    for report in reports
                    for event in importer.parse(report, import_context).events
                ]
                if completed.returncode != 0 and not any(
                    event.status in {EventStatus.FAILED, EventStatus.ERROR} for event in events
                ):
                    log_path = _write_runner_log(
                        context=context,
                        engine_name=engine_name,
                        stdout=completed.stdout,
                        stderr=completed.stderr,
                    )
                    events.append(
                        _runner_error_event(
                            context=context,
                            request=request,
                            engine_name=engine_name,
                            layer=layer,
                            error_type="ExternalSuiteExitCode",
                            message=(
                                "Suite command returned exit code "
                                f"{completed.returncode} without a failed or errored test"
                            ),
                            log_path=log_path,
                        )
                    )
        except (ImportErrorBase, OSError, ValueError) as exc:
            log_path = _write_runner_log(
                context=context,
                engine_name=engine_name,
                stdout=completed.stdout,
                stderr=completed.stderr,
            )
            events = [
                _runner_error_event(
                    context=context,
                    request=request,
                    engine_name=engine_name,
                    layer=layer,
                    error_type="JUnitReportInvalid",
                    message=str(exc),
                    log_path=log_path,
                )
            ]

    for event in events:
        context.emit(event)
    statuses = {event.status for event in events}
    run_status = (
        RunStatus.ERROR
        if EventStatus.ERROR in statuses
        else (RunStatus.FAILED if EventStatus.FAILED in statuses else RunStatus.PASSED)
    )
    exit_code = 2 if run_status == RunStatus.ERROR else (1 if run_status == RunStatus.FAILED else 0)
    return EngineResult(
        engine_name=engine_name,
        status=run_status,
        events=events,
        exit_code=exit_code,
        summary={
            "mode": "external_junit",
            "report_files": len(reports),
            "runner_exit_code": completed.returncode,
        },
    )


class ExternalJUnitEngineAdapter:
    """Engine adapter shared by external suite integrations that emit JUnit XML."""

    engine_name: str
    layer: LayerType
    description: str

    @property
    def metadata(self) -> EngineMetadata:
        return EngineMetadata(
            name=self.engine_name,
            version="0.1.0",
            layer=self.layer,
            description=self.description,
            capabilities=frozenset({EngineCapability.EXECUTE}),
        )

    def validate_config(self, config: dict[str, Any]) -> None:
        ExternalJUnitSuiteOptions.model_validate(config)

    def setup(self, context: EngineContext) -> None:
        return None

    def execute(self, request: ExecutionRequest, context: EngineContext) -> EngineResult:
        return run_external_junit_suite(
            engine_name=self.engine_name,
            layer=self.layer,
            request=request,
            context=context,
        )

    def teardown(self, context: EngineContext) -> None:
        return None
