"""ExplorationEngineAdapter (`explore`) implementing Explore -> Capture -> Compile -> Replay."""

from __future__ import annotations

import importlib.util
import json
import threading
import urllib.parse
from concurrent.futures import (
    Future,
    ThreadPoolExecutor,
    as_completed,
)
from concurrent.futures import (
    TimeoutError as FuturesTimeoutError,
)
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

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
from qamesh.core.events.trace import format_traceparent
from qamesh.core.execution.context import compute_file_sha256
from qamesh.core.plugins.hookspecs import hookimpl
from qamesh.engines.explore.compiler import compile_trace_to_pytest, compile_trace_to_yaml
from qamesh.engines.explore.explorer import (
    replay_exploration_trace,
    run_mobile_persona_exploration,
    run_web_persona_exploration,
)
from qamesh.engines.explore.models import ExplorationTrace, ExploreEngineOptions, PersonaSpec


def _resolve_url(raw_url: str, base_url: str | None) -> str:
    if base_url and not urllib.parse.urlparse(raw_url).scheme:
        return urllib.parse.urljoin(base_url.rstrip("/") + "/", raw_url.lstrip("/"))
    return raw_url


class ExplorationEngineAdapter:
    """Autonomous multi-device persona exploration, Visual QA, compilation, and replay."""

    def __init__(self) -> None:
        self._setup_lock = threading.Lock()
        self._setup_depth = 0

    @property
    def metadata(self) -> EngineMetadata:
        return EngineMetadata(
            name="explore",
            version="0.1.0",
            layer=LayerType.EXPLORATORY,
            description=(
                "Autonomous Explore -> Capture -> Compile -> Replay engine with multi-device "
                "persona swarm, Visual QA, and transparent non-silent self-healing proposals."
            ),
            capabilities=frozenset(
                {
                    EngineCapability.EXECUTE,
                    EngineCapability.DISCOVER,
                    EngineCapability.TRACING,
                    EngineCapability.SCREENSHOTS,
                    EngineCapability.EXPLORATORY,
                }
            ),
        )

    def validate_config(self, config: dict[str, Any]) -> None:
        ExploreEngineOptions.model_validate(config)

    def setup(self, context: EngineContext) -> None:
        with self._setup_lock:
            self._setup_depth += 1
        context.shared_state["explore_setup_ran"] = True

    def execute(self, request: ExecutionRequest, context: EngineContext) -> EngineResult:
        with self._setup_lock:
            if self._setup_depth <= 0:
                raise RuntimeError("ExplorationEngineAdapter.execute called before setup()")

        opts = ExploreEngineOptions.model_validate(request.options)
        mode = self._resolve_mode(opts)
        explore_root = context.artifacts_dir
        explore_root.mkdir(parents=True, exist_ok=True)
        root_span = new_span_id()

        if mode == "replay":
            if not opts.replay_trace_path:
                raise ValueError("Replay mode requires 'replay_trace_path'")
            context.check_cancelled()
            trace_data = json.loads(Path(opts.replay_trace_path).read_text(encoding="utf-8"))
            trace = ExplorationTrace.model_validate(trace_data)
            ev = self._execute_replay(trace, opts, request, context, explore_root, root_span)
            context.emit(ev)
            events = [ev]
        else:
            events = self._execute_swarm(mode, opts, request, context, explore_root, root_span)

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
            summary={"mode": mode, "events": len(events)},
        )

    def _resolve_mode(self, opts: ExploreEngineOptions) -> str:
        if opts.mode != "auto":
            return opts.mode
        if opts.replay_trace_path:
            return "replay"
        if opts.mobile_ws_url:
            return "mobile_swarm"
        return "web_explore"

    def _execute_replay(
        self,
        trace: ExplorationTrace,
        opts: ExploreEngineOptions,
        request: ExecutionRequest,
        context: EngineContext,
        explore_root: Path,
        root_span: str,
    ) -> EventSchemaV1:
        if importlib.util.find_spec("playwright") is None:
            raise RuntimeError("Playwright is required for exploration replay.")
        started_at = datetime.now(UTC)
        span_id = new_span_id()
        replay_res = replay_exploration_trace(
            trace=trace,
            opts=opts,
            trace_id=request.trace_id,
            run_id=request.run_id,
            span_id=span_id,
            artifacts_root=explore_root,
            context=context,
        )
        ended_at = datetime.now(UTC)

        proposals = list(replay_res.get("healing_proposals") or [])
        failed_step = replay_res.get("failed_step")
        failed_steps = list(replay_res.get("failed_steps") or [])
        evidence_refs = list(replay_res.get("evidence") or [])
        status = EventStatus.FAILED if failed_step is not None else EventStatus.PASSED
        error_obj: ExecutionError | None = None
        if failed_step is not None:
            msg = (
                f"Replay failed at step {failed_step['step_index']} "
                f"(selector {failed_step['selector']!r}); "
                f"recorded {len(failed_steps) or 1} failed step(s) and "
                f"{len(proposals)} pending healing proposal(s)"
            )
            error_obj = ExecutionError(
                error_type="ExplorationReplayFailure",
                message=msg,
                details={
                    "failed_step": failed_step,
                    "failed_steps": failed_steps,
                    "healing_proposals": proposals,
                    "original_failure_preserved": True,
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
            test_case=f"replay :: {trace.exploration_id}",
            status=status,
            started_at=started_at,
            ended_at=ended_at,
            environment=request.environment,
            device_info=trace.device_info,
            metrics={
                "steps_replayed": float(replay_res.get("steps_replayed", 0)),
                "failed_steps": float(len(failed_steps)),
                "healing_proposals": float(len(proposals)),
            },
            evidence=evidence_refs,
            error=error_obj,
            tags=["explore", "replay", "self-healing", "deterministic_replay"],
            metadata={
                "mode": "replay",
                "execution_mode": "deterministic_replay",
                "traceparent": format_traceparent(request.trace_id, span_id),
                "failed_steps": failed_steps,
                "healing_proposals": proposals,
                "healing_proposals_path": replay_res.get("healing_proposals_path"),
                "original_failure_preserved": True,
            },
        )

    def _execute_swarm(
        self,
        mode: str,
        opts: ExploreEngineOptions,
        request: ExecutionRequest,
        context: EngineContext,
        explore_root: Path,
        root_span: str,
    ) -> list[EventSchemaV1]:
        personas = list(opts.personas) or [PersonaSpec(name="default_explorer")]
        if request.test_filters:
            personas = [
                p
                for p in personas
                if any(f.lower() in p.name.lower() for f in request.test_filters)
            ]

        urls = [_resolve_url(u, opts.base_url) for u in opts.start_urls]
        if not urls and opts.base_url:
            urls = [opts.base_url]
        if mode == "web_explore":
            if importlib.util.find_spec("playwright") is None:
                raise RuntimeError("Playwright is required for web_explore mode.")
            if not urls:
                raise ValueError("Explore engine requires 'start_urls' or 'base_url'")
        elif mode == "mobile_swarm" and not opts.mobile_ws_url:
            raise ValueError("mobile_swarm mode requires 'mobile_ws_url'")

        tasks: list[tuple[PersonaSpec, str]] = (
            [(p, u) for p in personas for u in urls]
            if mode == "web_explore"
            else [(p, opts.mobile_ws_url or "mobile://device") for p in personas]
        )

        def _run_one(item: tuple[PersonaSpec, str]) -> EventSchemaV1:
            context.check_cancelled()
            persona, target_url = item
            span_id = new_span_id()
            started_at = datetime.now(UTC)

            if mode == "mobile_swarm":
                trace, evidence_refs = run_mobile_persona_exploration(
                    persona=persona,
                    opts=opts,
                    trace_id=request.trace_id,
                    run_id=request.run_id,
                    span_id=span_id,
                    artifacts_root=explore_root,
                    context=context,
                )
                visual_issues: list[dict[str, Any]] = []
            else:
                trace, evidence_refs, visual_issues = run_web_persona_exploration(
                    start_url=target_url,
                    persona=persona,
                    opts=opts,
                    trace_id=request.trace_id,
                    run_id=request.run_id,
                    span_id=span_id,
                    artifacts_root=explore_root,
                    context=context,
                )

            if opts.compile_draft:
                draft_ext = "py" if opts.draft_format == "pytest" else "yaml"
                draft_text = (
                    compile_trace_to_pytest(trace)
                    if opts.draft_format == "pytest"
                    else compile_trace_to_yaml(trace)
                )
                draft_path = explore_root / f"draft_{trace.exploration_id}.{draft_ext}"
                draft_path.write_text(draft_text, encoding="utf-8")
                evidence_refs.append(
                    EvidenceRef(
                        kind=EvidenceKind.ARTIFACT,
                        path=str(draft_path),
                        media_type="text/plain",
                        sha256=compute_file_sha256(draft_path),
                        description=f"Compiled {opts.draft_format} draft test",
                    )
                )

            ended_at = datetime.now(UTC)
            status = (
                EventStatus.FAILED
                if opts.fail_on_visual_issues and visual_issues
                else EventStatus.PASSED
            )
            error_obj = (
                ExecutionError(
                    error_type="VisualQAIssueError",
                    message=(
                        f"Persona '{persona.name}' detected {len(visual_issues)} visual issue(s)"
                    ),
                    details={"issues": visual_issues[:10]},
                )
                if status == EventStatus.FAILED
                else None
            )

            execution_mode = str(trace.summary.get("execution_mode") or "deterministic_dom")
            return EventSchemaV1(
                run_id=request.run_id,
                trace_id=request.trace_id,
                span_id=span_id,
                parent_span_id=root_span,
                engine_name=self.metadata.name,
                layer=self.metadata.layer,
                suite_name=request.suite_name,
                test_case=f"explore :: {persona.name}",
                status=status,
                started_at=started_at,
                ended_at=ended_at,
                environment=request.environment,
                device_info=persona.to_device_info(),
                metrics={
                    "steps_captured": float(len(trace.steps)),
                    "urls_visited": float(len(trace.visited_urls)),
                    "visual_issues": float(len(visual_issues)),
                },
                evidence=evidence_refs,
                error=error_obj,
                tags=["explore", mode, persona.platform, execution_mode],
                metadata={
                    "mode": mode,
                    "execution_mode": execution_mode,
                    "strategy": persona.strategy,
                    "exploration_id": trace.exploration_id,
                    "traceparent": format_traceparent(request.trace_id, span_id),
                },
            )

        if len(tasks) > 1 and opts.max_workers > 1:
            workers = min(opts.max_workers, len(tasks))
            ordered_events: list[EventSchemaV1 | None] = [None] * len(tasks)
            next_to_emit = 0
            pool = ThreadPoolExecutor(max_workers=workers)
            timed_out = False
            try:
                fut_to_idx: dict[Future[EventSchemaV1], int] = {
                    pool.submit(_run_one, task): idx for idx, task in enumerate(tasks)
                }
                pool_timeout = context.remaining_timeout()
                try:
                    for fut in as_completed(fut_to_idx, timeout=pool_timeout):
                        idx = fut_to_idx[fut]
                        ordered_events[idx] = fut.result()
                        while (
                            next_to_emit < len(ordered_events)
                            and ordered_events[next_to_emit] is not None
                        ):
                            ready_ev = ordered_events[next_to_emit]
                            if ready_ev is not None:
                                context.emit(ready_ev)
                            next_to_emit += 1
                except FuturesTimeoutError as exc:
                    timed_out = True
                    context.trigger_cancel()
                    for pending_fut in fut_to_idx:
                        pending_fut.cancel()
                    raise TimeoutError(
                        "Parallel exploratory execution exceeded remaining run deadline"
                    ) from exc
                except BaseException:
                    timed_out = True
                    context.trigger_cancel()
                    for pending_fut in fut_to_idx:
                        pending_fut.cancel()
                    raise
                finally:
                    for idx in range(next_to_emit, len(ordered_events)):
                        partial_ev = ordered_events[idx]
                        if partial_ev is not None:
                            context.emit(partial_ev)
            finally:
                pool.shutdown(wait=not timed_out, cancel_futures=True)
            return [ev for ev in ordered_events if ev is not None]

        emitted: list[EventSchemaV1] = []
        for task in tasks:
            ev = _run_one(task)
            context.emit(ev)
            emitted.append(ev)
        return emitted

    def teardown(self, context: EngineContext) -> None:
        with self._setup_lock:
            self._setup_depth = max(0, self._setup_depth - 1)
        context.shared_state["explore_teardown_ran"] = True


class ExplorationEnginePlugin:
    """Built-in pluggy plugin exposing ExplorationEngineAdapter."""

    @hookimpl
    def qamesh_register_engines(self) -> list[EngineAdapter]:
        return [ExplorationEngineAdapter()]
