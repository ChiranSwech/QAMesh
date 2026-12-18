"""Top-level importable EngineAdapter fixtures for isolated worker process tests."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

from qamesh.core.contracts.engine import (
    EngineCapability,
    EngineContext,
    EngineMetadata,
    EngineResult,
    ExecutionRequest,
)
from qamesh.core.events.schema_v1 import (
    EventSchemaV1,
    EventStatus,
    LayerType,
    RunStatus,
    new_span_id,
)


class UncooperativeSideEffectAdapter:
    """Module-level EngineAdapter that writes side-effect heartbeats while ignoring cancel."""

    @property
    def metadata(self) -> EngineMetadata:
        return EngineMetadata(
            name="uncoop_isolated",
            version="0.1.0",
            layer=LayerType.CORE,
            description="Test adapter performing external side effects past timeout",
            capabilities=frozenset({EngineCapability.EXECUTE}),
        )

    def validate_config(self, config: dict[str, Any]) -> None:
        _ = config

    def setup(self, context: EngineContext) -> None:
        _ = context

    def execute(self, request: ExecutionRequest, context: EngineContext) -> EngineResult:
        marker_file = Path(str(request.options["marker_file"]))
        pid_file = Path(str(request.options["pid_file"]))
        pid_file.write_text(str(os.getpid()), encoding="utf-8")

        ev = EventSchemaV1(
            run_id=request.run_id,
            trace_id=request.trace_id,
            span_id=new_span_id(),
            engine_name=self.metadata.name,
            layer=self.metadata.layer,
            suite_name=request.suite_name,
            test_case="partial_before_timeout",
            status=EventStatus.PASSED,
            environment=request.environment,
        )
        context.emit(ev)

        ignore_cancel = bool(request.options.get("ignore_cancel", True))
        total_seconds = float(request.options.get("sleep_seconds", 30.0))
        deadline = time.monotonic() + total_seconds
        tick = 0
        while time.monotonic() < deadline:
            if not ignore_cancel:
                context.check_cancelled()
            tick += 1
            with marker_file.open("a", encoding="utf-8") as handle:
                handle.write(f"tick:{tick}\n")
                handle.flush()
            time.sleep(0.05)

        return EngineResult(
            engine_name=self.metadata.name,
            status=RunStatus.PASSED,
            events=[ev],
            exit_code=0,
        )

    def teardown(self, context: EngineContext) -> None:
        marker = context.artifacts_dir / "teardown.ran"
        marker.write_text("teardown_ok", encoding="utf-8")
