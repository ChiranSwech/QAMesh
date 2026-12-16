"""Reusable EngineAdapter contract tests validating lifecycle and event conformance."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from qamesh.core.config import QAMeshConfig
from qamesh.core.contracts import (
    EngineAdapter,
    EngineContext,
    EngineResult,
    ExecutionRequest,
)
from qamesh.core.events import EVENT_SCHEMA_VERSION, EventSchemaV1, RunStatus, new_trace_id
from qamesh.core.execution import ExecutionRunner
from qamesh.core.plugins import PluginRegistry
from qamesh.core.storage import SQLiteStore
from qamesh.engines.dummy import DummyEngineAdapter


def _build_dummy_adapter() -> EngineAdapter:
    return DummyEngineAdapter()


@pytest.mark.contract
@pytest.mark.parametrize("adapter_factory", [_build_dummy_adapter])
def test_engine_adapter_protocol_and_lifecycle_contract(
    adapter_factory: Any,
    tmp_path: Path,
) -> None:
    adapter: EngineAdapter = adapter_factory()
    assert isinstance(adapter, EngineAdapter)

    meta = adapter.metadata
    assert meta.name
    assert meta.version

    adapter.validate_config({})
    artifacts_dir = tmp_path / "artifacts" / meta.name
    artifacts_dir.mkdir(parents=True, exist_ok=True)

    emitted: list[EventSchemaV1] = []
    ctx = EngineContext(
        run_id="contract-run-1",
        trace_id=new_trace_id(),
        project_name="contract-project",
        environment="test",
        artifacts_dir=artifacts_dir,
        on_event=emitted.append,
    )
    req = ExecutionRequest(
        run_id=ctx.run_id,
        trace_id=ctx.trace_id,
        suite_name="contract-suite",
        environment=ctx.environment,
    )

    adapter.setup(ctx)
    try:
        result: EngineResult = adapter.execute(req, ctx)
    finally:
        adapter.teardown(ctx)

    assert result.engine_name == meta.name
    assert result.events, "Adapter contract expects at least one EventSchemaV1"

    for ev in result.events:
        validated = EventSchemaV1.model_validate(ev.model_dump(mode="python"))
        assert validated.schema_version == EVENT_SCHEMA_VERSION
        assert validated.run_id == ctx.run_id
        assert validated.trace_id == ctx.trace_id
        assert validated.engine_name == meta.name
        for ref in validated.evidence:
            assert Path(ref.path).is_file(), f"Evidence file missing on disk: {ref.path}"


@pytest.mark.contract
def test_dummy_engine_invalid_config_and_crash_teardown(
    tmp_config: QAMeshConfig,
    sqlite_store: SQLiteStore,
    dummy_registry: PluginRegistry,
) -> None:
    adapter = dummy_registry.get_engine("dummy")
    with pytest.raises(ValueError):
        adapter.validate_config({"scenario": "nonexistent"})
    with pytest.raises(ValueError):
        adapter.validate_config({"count": 0})

    runner = ExecutionRunner(config=tmp_config, registry=dummy_registry, store=sqlite_store)
    run_record, events = runner.run(
        engines=["dummy"],
        engine_options_override={"dummy": {"scenario": "error"}},
    )

    assert run_record.status == RunStatus.ERROR
    assert run_record.error_events == 1
    assert len(events) == 1
    assert events[0].error is not None
    assert "Simulated dummy engine crash" in events[0].error.message
