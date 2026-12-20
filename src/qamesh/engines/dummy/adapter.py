"""Deterministic dummy engine registered via pluggy entry points."""

from __future__ import annotations

import hashlib
import json
import threading
from datetime import UTC, datetime, timedelta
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
from qamesh.core.plugins.hookspecs import hookimpl

VALID_SCENARIOS: frozenset[str] = frozenset({"pass", "fail", "skip", "mixed", "error"})


class DummyEngineAdapter:
    """Reference engine adapter emitting deterministic EventSchemaV1 events."""

    def __init__(self) -> None:
        self._setup_lock = threading.Lock()
        self._setup_depth = 0
        self._setup_completed = False
        self._teardown_completed = False

    @property
    def metadata(self) -> EngineMetadata:
        return EngineMetadata(
            name="dummy",
            version="0.0.1",
            layer=LayerType.CORE,
            description=(
                "Deterministic reference engine validating QAMesh execution and evidence contracts."
            ),
            capabilities=frozenset({EngineCapability.EXECUTE, EngineCapability.DISCOVER}),
        )

    def validate_config(self, config: dict[str, Any]) -> None:
        scenario = config.get("scenario", "pass")
        if scenario not in VALID_SCENARIOS:
            allowed = ", ".join(sorted(VALID_SCENARIOS))
            raise ValueError(f"Unsupported dummy scenario '{scenario}'. Choose one of: {allowed}")
        count = config.get("count", 1)
        if not isinstance(count, int) or isinstance(count, bool) or count < 1:
            raise ValueError("Dummy engine option 'count' must be a positive integer")

    def setup(self, context: EngineContext) -> None:
        with self._setup_lock:
            self._setup_depth += 1
            self._setup_completed = True
            self._teardown_completed = False
        context.shared_state["dummy_setup_ran"] = True

    def execute(self, request: ExecutionRequest, context: EngineContext) -> EngineResult:
        with self._setup_lock:
            if self._setup_depth <= 0:
                raise RuntimeError("DummyEngineAdapter.execute called before setup()")

        scenario = str(request.options.get("scenario", "pass"))
        count = int(request.options.get("count", 1))
        if scenario == "error":
            raise RuntimeError("Simulated dummy engine crash")

        case_specs = self._cases_for_scenario(scenario, count)
        if request.test_filters:
            filters = [f.lower() for f in request.test_filters]
            case_specs = [
                (name, status)
                for name, status in case_specs
                if any(flt in name.lower() for flt in filters)
            ]

        events: list[EventSchemaV1] = []
        root_span = new_span_id()

        for index, (case_name, status) in enumerate(case_specs, start=1):
            context.check_cancelled()
            started = datetime.now(UTC)
            ended = started + timedelta(milliseconds=12.5 * index)
            log_path = context.artifacts_dir / f"{case_name}.json"
            payload = json.dumps(
                {
                    "run_id": request.run_id,
                    "trace_id": request.trace_id,
                    "test_case": case_name,
                    "status": status.value,
                    "scenario": scenario,
                },
                indent=2,
            ).encode("utf-8")
            log_path.write_bytes(payload)
            digest = hashlib.sha256(payload).hexdigest()

            error_obj = (
                ExecutionError(
                    error_type="DummyAssertionError",
                    message=f"Simulated failure for {case_name}",
                    details={"scenario": scenario, "case_index": index},
                )
                if status == EventStatus.FAILED
                else None
            )

            event = EventSchemaV1(
                run_id=request.run_id,
                trace_id=request.trace_id,
                span_id=new_span_id(),
                parent_span_id=root_span,
                engine_name=self.metadata.name,
                layer=self.metadata.layer,
                suite_name=request.suite_name,
                test_case=case_name,
                status=status,
                started_at=started,
                ended_at=ended,
                environment=request.environment,
                metrics={"assertion_count": float(index), "latency_ms": 12.5 * index},
                evidence=[
                    EvidenceRef(
                        kind=EvidenceKind.LOG,
                        path=str(log_path),
                        media_type="application/json",
                        sha256=digest,
                        description=f"Structured dummy log for {case_name}",
                    )
                ],
                error=error_obj,
                tags=["dummy", f"scenario:{scenario}"],
            )
            context.emit(event)
            events.append(event)

        run_status = (
            RunStatus.FAILED
            if any(ev.status == EventStatus.FAILED for ev in events)
            else RunStatus.PASSED
        )
        exit_code = 1 if run_status == RunStatus.FAILED else 0
        return EngineResult(
            engine_name=self.metadata.name,
            status=run_status,
            events=events,
            exit_code=exit_code,
            summary={"scenario": scenario, "executed": len(events)},
        )

    def teardown(self, context: EngineContext) -> None:
        with self._setup_lock:
            self._setup_depth = max(0, self._setup_depth - 1)
            self._setup_completed = self._setup_depth > 0
            self._teardown_completed = self._setup_depth == 0
        context.shared_state["dummy_teardown_ran"] = True

    @staticmethod
    def _cases_for_scenario(scenario: str, count: int) -> list[tuple[str, EventStatus]]:
        if scenario == "mixed":
            return [
                ("test_dummy_healthcheck", EventStatus.PASSED),
                ("test_dummy_expected_failure", EventStatus.FAILED),
                ("test_dummy_conditional_skip", EventStatus.SKIPPED),
            ]
        status_map = {
            "pass": EventStatus.PASSED,
            "fail": EventStatus.FAILED,
            "skip": EventStatus.SKIPPED,
        }
        target_status = status_map[scenario]
        return [(f"test_dummy_{scenario}_{idx}", target_status) for idx in range(1, count + 1)]


class DummyEnginePlugin:
    """pluggy plugin exposing DummyEngineAdapter via qamesh.engines entry point."""

    @hookimpl
    def qamesh_register_engines(self) -> list[EngineAdapter]:
        return [DummyEngineAdapter()]
