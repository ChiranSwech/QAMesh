"""Unified AI Evals engine adapter (DeepEval, Ragas, Promptfoo, and deterministic cases)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from qamesh.core.config import redact_secrets
from qamesh.core.contracts.ai import LLMCompletionRequest, ModelProviderAdapter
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
from qamesh.engines.evals.models import EvalMetricScore, EvalResultRecord, EvalsEngineOptions
from qamesh.engines.evals.normalizers import (
    evaluate_deterministic_cases,
    normalize_deepeval_payload,
    normalize_promptfoo_payload,
    normalize_ragas_payload,
)


def _safe_slug(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]+", "_", name).strip("_")[:80] or "eval_case"


def _parse_llm_judge_json(raw_text: str) -> dict[str, Any]:
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.DOTALL).strip()
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
        if match:
            try:
                parsed = json.loads(match.group(0))
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                pass
    raise RuntimeError(f"AI judge returned non-JSON payload: {cleaned[:240]}")


class EvalsEngineAdapter:
    """Normalizes DeepEval, Ragas, Promptfoo, and deterministic AI evals into EventSchemaV1."""

    def __init__(self) -> None:
        self._setup_lock = threading.Lock()
        self._setup_depth = 0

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
        with self._setup_lock:
            self._setup_depth += 1
        context.shared_state["evals_setup_ran"] = True

    def execute(self, request: ExecutionRequest, context: EngineContext) -> EngineResult:
        with self._setup_lock:
            if self._setup_depth <= 0:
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
            if isinstance(payload, (dict, list)):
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
        if opts.mode == "llm_provider" or (opts.ai_provider is not None and opts.cases):
            records.extend(self._run_llm_provider_eval(opts, context))
        elif opts.cases:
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
                    "evaluation_mode": rec.evaluation_mode,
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
                tags=["evals", rec.framework, rec.evaluation_mode],
                metadata={
                    "framework": rec.framework,
                    "evaluation_mode": rec.evaluation_mode,
                    "traceparent": traceparent,
                },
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
            summary={
                "evaluated": len(events),
                "passed": sum(1 for r in records if r.passed),
                "evaluation_modes": sorted({r.evaluation_mode for r in records}),
            },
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
            timeout_log = eval_dir / "promptfoo-timeout.log"
            timeout_log.write_text(
                redact_text(
                    f"Promptfoo timed out after {effective_timeout}s: {' '.join(cmd)}\n"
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
                    message=f"Promptfoo evaluation exceeded timeout of {effective_timeout}s",
                ),
                tags=["evals", "promptfoo", "timeout"],
            )
            return [], timeout_event

        if not out_path.is_file():
            if proc.stdout.strip().startswith("{"):
                out_path.write_text(redact_text(proc.stdout), encoding="utf-8")
            else:
                raise RuntimeError(
                    f"Promptfoo exited with code {proc.returncode} without writing JSON output: "
                    f"{redact_text(proc.stderr[-500:])}"
                )

        try:
            payload = json.loads(out_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise RuntimeError(
                f"Promptfoo exited with code {proc.returncode} and wrote malformed JSON output "
                f"at {out_path}: {exc}"
            ) from exc
        if isinstance(payload, dict):
            out_path.write_text(
                json.dumps(redact_secrets(payload), indent=2, default=str),
                encoding="utf-8",
            )
        if not isinstance(payload, (dict, list)):
            if proc.returncode != 0:
                raise RuntimeError(
                    f"Promptfoo exited with code {proc.returncode} and non-JSON-object output: "
                    f"{redact_text(proc.stderr[-500:] or proc.stdout[-500:])}"
                )
            return [], None
        normalized = normalize_promptfoo_payload(
            payload,
            default_threshold=opts.pass_threshold,
            evaluation_mode="promptfoo_cli",
        )
        if not normalized and proc.returncode != 0:
            raise RuntimeError(
                f"Promptfoo exited with code {proc.returncode} without producing results: "
                f"{redact_text(proc.stderr[-500:] or proc.stdout[-500:])}"
            )
        return normalized, None

    def _run_llm_provider_eval(
        self,
        opts: EvalsEngineOptions,
        context: EngineContext,
    ) -> list[EvalResultRecord]:
        resolved = context.resolve_ai_provider(opts.ai_provider, kind="llm")
        if resolved is None or not isinstance(resolved[0], ModelProviderAdapter):
            if opts.ai_provider:
                raise RuntimeError(
                    f"Requested AI provider '{opts.ai_provider}' is not enabled or registered "
                    "for Evals engine."
                )
            raise RuntimeError(
                "Evals mode 'llm_provider' requires at least one enabled ModelProviderAdapter "
                "configured under 'providers'."
            )
        if not opts.cases:
            raise ValueError("Evals 'llm_provider' mode requires non-empty 'cases'.")

        provider_obj, provider_opts = resolved
        if not isinstance(provider_obj, ModelProviderAdapter):
            raise RuntimeError("Resolved AI provider does not implement ModelProviderAdapter.")
        provider: ModelProviderAdapter = provider_obj
        rubric = opts.ai_rubric or (
            "Grade the candidate response from 0.0 to 1.0 against accuracy, completeness, and "
            "groundedness. Return strict JSON with keys 'score' (float 0..1), 'passed' (bool), "
            "and 'reason' (string)."
        )
        default_model = (
            str(provider_opts.get("model"))
            if isinstance(provider_opts.get("model"), str) and provider_opts.get("model")
            else None
        )

        out: list[EvalResultRecord] = []
        for case in opts.cases:
            context.check_cancelled()
            rem_llm = context.remaining_timeout()
            if rem_llm is not None and rem_llm <= 0.0:
                raise TimeoutError("Remaining run timeout expired before LLM eval case")
            threshold = case.min_score if case.min_score is not None else opts.pass_threshold
            total_latency = 0.0
            has_latency = False
            total_cost = 0.0
            has_cost = False

            actual_output = case.actual_output
            model_name = case.model_name or default_model
            if actual_output is None:
                rem_gen = context.remaining_timeout()
                gen_resp = provider.complete(
                    LLMCompletionRequest(
                        prompt=case.prompt,
                        system_prompt="Provide a concise, accurate answer.",
                        model=model_name,
                        timeout_seconds=max(0.001, rem_gen) if rem_gen is not None else None,
                    ),
                    config=provider_opts,
                )
                actual_output = gen_resp.text
                model_name = gen_resp.model
                if gen_resp.latency_ms is not None:
                    total_latency += gen_resp.latency_ms
                    has_latency = True
                if gen_resp.cost_usd is not None:
                    total_cost += gen_resp.cost_usd
                    has_cost = True

            judge_parts = [f"Prompt: {case.prompt}", f"Actual output: {actual_output}"]
            if case.expected_output:
                judge_parts.append(f"Expected output: {case.expected_output}")
            if case.retrieval_context:
                ctx_joined = "\n- ".join(case.retrieval_context)
                judge_parts.append(f"Retrieval context:\n- {ctx_joined}")
            rem_judge = context.remaining_timeout()
            if rem_judge is not None and rem_judge <= 0.0:
                raise TimeoutError("Remaining run timeout expired before LLM judge call")
            judge_resp = provider.complete(
                LLMCompletionRequest(
                    prompt="\n\n".join(judge_parts),
                    system_prompt=rubric,
                    model=model_name,
                    json_mode=True,
                    timeout_seconds=max(0.001, rem_judge) if rem_judge is not None else None,
                ),
                config=provider_opts,
            )
            if judge_resp.latency_ms is not None:
                total_latency += judge_resp.latency_ms
                has_latency = True
            if judge_resp.cost_usd is not None:
                total_cost += judge_resp.cost_usd
                has_cost = True

            parsed = _parse_llm_judge_json(judge_resp.text)
            raw_score = parsed.get("score")
            if not isinstance(raw_score, (int, float)) or isinstance(raw_score, bool):
                raise RuntimeError(
                    f"AI provider '{judge_resp.provider_name}' judge response missing numeric "
                    "'score'."
                )
            score = round(min(1.0, max(0.0, float(raw_score))), 4)
            passed = score >= threshold
            judge_passed_raw = parsed.get("passed")
            reason = str(parsed.get("reason") or "") or None
            fw_name = (
                provider.metadata.name if case.framework == "deterministic" else case.framework
            )

            out.append(
                EvalResultRecord(
                    framework=fw_name,
                    case_name=case.name,
                    overall_score=score,
                    passed=passed,
                    metrics=[
                        EvalMetricScore(
                            metric_name="llm_judge",
                            score=score,
                            threshold=threshold,
                            passed=passed,
                            reason=reason,
                        )
                    ],
                    latency_ms=round(total_latency, 3) if has_latency else None,
                    cost_usd=round(total_cost, 6) if has_cost else None,
                    model_name=judge_resp.model,
                    evaluation_mode="llm_provider",
                    prompt=case.prompt,
                    actual_output=actual_output,
                    expected_output=case.expected_output,
                    metadata={
                        "provider": judge_resp.provider_name,
                        "rubric": rubric,
                        "tags": list(case.tags),
                        **(
                            {"judge_raw_passed": judge_passed_raw}
                            if isinstance(judge_passed_raw, bool)
                            else {}
                        ),
                    },
                )
            )
        return out

    def teardown(self, context: EngineContext) -> None:
        with self._setup_lock:
            self._setup_depth = max(0, self._setup_depth - 1)
        context.shared_state["evals_teardown_ran"] = True


class EvalsEnginePlugin:
    """Built-in pluggy plugin exposing EvalsEngineAdapter."""

    @hookimpl
    def qamesh_register_engines(self) -> list[EngineAdapter]:
        return [EvalsEngineAdapter()]
