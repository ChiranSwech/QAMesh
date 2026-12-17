"""Unified AI Evals engine adapter (DeepEval, Ragas, Promptfoo, and deterministic cases)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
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
from qamesh.engines.evals.models import EvalResultRecord, EvalsEngineOptions
from qamesh.engines.evals.normalizers import (
    evaluate_deterministic_cases,
    normalize_deepeval_payload,
    normalize_promptfoo_payload,
    normalize_ragas_payload,
)


def _safe_slug(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]+", "_", name).strip("_")[:80] or "eval_case"


class EvalsEngineAdapter:
    """Normalizes DeepEval, Ragas, Promptfoo, and deterministic AI evals into EventSchemaV1."""

    def __init__(self) -> None:
        self._initialized = False

    @property
    def metadata(self) -> EngineMetadata:
        return EngineMetadata(
            name="evals",
            version="0.1.0",
            layer=LayerType.AI_EVAL,
            description=(
                "Unified AI evaluation adapter supporting DeepEval, Ragas, Promptfoo CLI, "
                "and zero-API-key deterministic scoring normalized into EvalResult events."
            ),
            capabilities=frozenset(
                {
                    EngineCapability.EXECUTE,
                    EngineCapability.DISCOVER,
                    EngineCapability.TRACING,
                    EngineCapability.AI_EVAL,
                }
            ),
        )

    def validate_config(self, config: dict[str, Any]) -> None:
        EvalsEngineOptions.model_validate(config)

    def setup(self, context: EngineContext) -> None:
        self._initialized = True
        context.shared_state["evals_setup_ran"] = True

    def execute(self, request: ExecutionRequest, context: EngineContext) -> EngineResult:
        if not self._initialized:
            raise RuntimeError("EvalsEngineAdapter.execute called before setup()")

        opts = EvalsEngineOptions.model_validate(request.options)
        root_span = new_span_id()
        records: list[EvalResultRecord] = []

        if opts.deepeval_report_path:
            payload = json.loads(Path(opts.deepeval_report_path).read_text(encoding="utf-8"))
            records.extend(
                normalize_deepeval_payload(payload, default_threshold=opts.pass_threshold)
            )
        if opts.ragas_report_path:
            payload = json.loads(Path(opts.ragas_report_path).read_text(encoding="utf-8"))
            records.extend(normalize_ragas_payload(payload, default_threshold=opts.pass_threshold))
        if opts.promptfoo_report_path:
            payload = json.loads(Path(opts.promptfoo_report_path).read_text(encoding="utf-8"))
            if isinstance(payload, dict):
                records.extend(
                    normalize_promptfoo_payload(payload, default_threshold=opts.pass_threshold)
                )
        promptfoo_timeout_events: list[EventSchemaV1] = []
        if opts.promptfoo_config or opts.promptfoo_command or opts.mode == "promptfoo":
            pf_records, pf_timeout_event = self._run_promptfoo_subprocess(
                opts, request, context, root_span=root_span
            )
            records.extend(pf_records)
            if pf_timeout_event is not None:
                promptfoo_timeout_events.append(pf_timeout_event)
        if opts.cases:
            records.extend(
                evaluate_deterministic_cases(opts.cases, default_threshold=opts.pass_threshold)
            )

        if request.test_filters:
            records = [
                r
                for r in records
                if any(f.lower() in r.case_name.lower() for f in request.test_filters)
            ]

        if not records and not promptfoo_timeout_events:
            raise ValueError(
                "Evals engine requires 'cases', a report path (deepeval/ragas/promptfoo), "
                "or Promptfoo config/command."
            )

        events: list[EventSchemaV1] = []
        eval_dir = context.artifacts_dir
        eval_dir.mkdir(parents=True, exist_ok=True)

        for idx, rec in enumerate(records, start=1):
            started_at = datetime.now(UTC)
            span_id = new_span_id()
            traceparent = format_traceparent(request.trace_id, span_id)
            slug = _safe_slug(f"{idx}_{rec.framework}_{rec.case_name}")
            artifact_path = eval_dir / f"{slug}.json"
            artifact_path.write_text(
                json.dumps(redact_secrets(rec.model_dump(mode="json")), indent=2, default=str),
                encoding="utf-8",
            )

            metrics_map: dict[str, float] = {
                "eval_score": rec.overall_score,
                "eval_passed": 1.0 if rec.passed else 0.0,
                "metrics_passed": float(sum(1 for m in rec.metrics if m.passed)),
                "metrics_failed": float(sum(1 for m in rec.metrics if not m.passed)),
            }
            for m in rec.metrics:
                metrics_map[f"metric_{_safe_slug(m.metric_name)}"] = m.score
            if rec.latency_ms is not None:
                metrics_map["latency_ms"] = rec.latency_ms
            if rec.cost_usd is not None:
                metrics_map["cost_usd"] = rec.cost_usd

            err: ExecutionError | None = None
            status = EventStatus.PASSED
            if not rec.passed:
                status = EventStatus.FAILED
                failed_names = ", ".join(m.metric_name for m in rec.metrics if not m.passed)
                err = ExecutionError(
                    error_type="EvalThresholdError",
                    message=(
                        f"AI eval '{rec.case_name}' ({rec.framework}) scored "
                        f"{rec.overall_score:.3f} (failed metrics: {failed_names or 'overall'})"
                    ),
                    details={"metrics": [m.model_dump(mode="json") for m in rec.metrics]},
                )

            ended_at = datetime.now(UTC)
            ev = EventSchemaV1(
                run_id=request.run_id,
                trace_id=request.trace_id,
                span_id=span_id,
                parent_span_id=root_span,
                engine_name=self.metadata.name,
                layer=self.metadata.layer,
                suite_name=request.suite_name,
                test_case=rec.case_name,
                status=status,
                started_at=started_at,
                ended_at=ended_at,
                duration_ms=rec.latency_ms,
                environment=request.environment,
                device_info={
                    "framework": rec.framework,
                    "model_name": rec.model_name or "deterministic",
                },
                metrics=metrics_map,
                evidence=[
                    EvidenceRef(
                        kind=EvidenceKind.REPORT,
                        path=str(artifact_path),
                        media_type="application/json",
                        sha256=compute_file_sha256(artifact_path),
                        description=f"Normalized EvalResult ({rec.framework}) for {rec.case_name}",
                    )
                ],
                error=err,
                tags=["evals", rec.framework],
                metadata={"framework": rec.framework, "traceparent": traceparent},
            )
            context.emit(ev)
            events.append(ev)

        for timeout_ev in promptfoo_timeout_events:
            context.emit(timeout_ev)
            events.append(timeout_ev)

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
            summary={"evaluated": len(events), "passed": sum(1 for r in records if r.passed)},
        )

    def _run_promptfoo_subprocess(
        self,
        opts: EvalsEngineOptions,
        request: ExecutionRequest,
        context: EngineContext,
        *,
        root_span: str | None = None,
    ) -> tuple[list[EvalResultRecord], EventSchemaV1 | None]:
        eval_dir = context.artifacts_dir
        eval_dir.mkdir(parents=True, exist_ok=True)
        out_path = eval_dir / "promptfoo-raw.json"

        if opts.promptfoo_command:
            cmd = [
                arg.replace("{output}", str(out_path)).replace(
                    "{config}",
                    opts.promptfoo_config or "",
                )
                for arg in opts.promptfoo_command
            ]
        else:
            npx_bin = shutil.which("npx")
            if npx_bin is None:
                raise RuntimeError("npx was not found on PATH for promptfoo execution.")
            cmd = [npx_bin, "promptfoo", "eval", "--output", str(out_path)]
            if opts.promptfoo_config:
                cmd.extend(["--config", opts.promptfoo_config])
            cmd.extend(opts.promptfoo_args)

        env = os.environ.copy()
        env["QAMESH_RUN_ID"] = request.run_id
        env["QAMESH_TRACE_ID"] = request.trace_id
        env["PROMPTFOO_OUTPUT_PATH"] = str(out_path)

        started_at = datetime.now(UTC)
        try:
            proc = run_managed_subprocess(
                cmd,
                env=env,
                timeout_seconds=request.timeout_seconds,
                context=context,
            )
        except subprocess.TimeoutExpired as exc:
            ended_at = datetime.now(UTC)
            timeout_log = eval_dir / "promptfoo-timeout.log"
            timeout_log.write_text(
                redact_text(
                    f"Promptfoo timed out after {request.timeout_seconds}s: {' '.join(cmd)}\n"
                    f"STDOUT:\n{exc.stdout or ''}\n\nSTDERR:\n{exc.stderr or ''}\n"
                ),
                encoding="utf-8",
            )
            timeout_event = EventSchemaV1(
                run_id=request.run_id,
                trace_id=request.trace_id,
                span_id=new_span_id(),
                parent_span_id=root_span,
                engine_name=self.metadata.name,
                layer=self.metadata.layer,
                suite_name=request.suite_name,
                test_case="promptfoo::timeout",
                status=EventStatus.ERROR,
                started_at=started_at,
                ended_at=ended_at,
                environment=request.environment,
                evidence=[
                    EvidenceRef(
                        kind=EvidenceKind.LOG,
                        path=str(timeout_log),
                        media_type="text/plain",
                        sha256=compute_file_sha256(timeout_log),
                        description="Promptfoo subprocess timeout log",
                    )
                ],
                error=ExecutionError(
                    error_type="TimeoutExpired",
                    message=f"Promptfoo evaluation exceeded timeout of {request.timeout_seconds}s",
                ),
                tags=["evals", "promptfoo", "timeout"],
            )
            return [], timeout_event

        if not out_path.is_file():
            if proc.stdout.strip().startswith("{"):
                out_path.write_text(proc.stdout, encoding="utf-8")
            else:
                raise RuntimeError(
                    f"Promptfoo exited with code {proc.returncode} without writing JSON output: "
                    f"{redact_text(proc.stderr[-500:])}"
                )

        payload = json.loads(out_path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            return [], None
        return normalize_promptfoo_payload(payload, default_threshold=opts.pass_threshold), None

    def teardown(self, context: EngineContext) -> None:
        self._initialized = False
        context.shared_state["evals_teardown_ran"] = True


class EvalsEnginePlugin:
    """Built-in pluggy plugin exposing EvalsEngineAdapter."""

    @hookimpl
    def qamesh_register_engines(self) -> list[EngineAdapter]:
        return [EvalsEngineAdapter()]
