"""Unit tests for pluggy plugin registry, extensibility, and SessionLockManager."""

from __future__ import annotations

from typing import Any

import pytest

from qamesh.core.contracts import (
    EngineAdapter,
    EngineContext,
    EngineMetadata,
    EngineResult,
    ExecutionRequest,
)
from qamesh.core.events import EventSchemaV1, EventStatus, LayerType, RunStatus
from qamesh.core.execution import ExecutionRunner, SessionLockError, SessionLockManager
from qamesh.core.plugins import (
    PluginRegistry,
    PluginRegistryError,
    build_default_registry,
    hookimpl,
)
from qamesh.core.storage import SQLiteStore


class _ExternalCustomEngine:
    """Example external plugin engine registered without modifying core."""

    @property
    def metadata(self) -> EngineMetadata:
        return EngineMetadata(
            name="custom_ext",
            version="0.1.0",
            layer=LayerType.API,
            description="External test engine plugin",
        )

    def validate_config(self, config: dict[str, Any]) -> None:
        return None

    def setup(self, context: EngineContext) -> None:
        return None

    def execute(self, request: ExecutionRequest, context: EngineContext) -> EngineResult:
        event = EventSchemaV1(
            run_id=request.run_id,
            trace_id=request.trace_id,
            engine_name=self.metadata.name,
            layer=self.metadata.layer,
            suite_name=request.suite_name,
            test_case="test_external_endpoint",
            status=EventStatus.PASSED,
        )
        return EngineResult(engine_name=self.metadata.name, status=RunStatus.PASSED, events=[event])

    def teardown(self, context: EngineContext) -> None:
        return None


class _ExternalPlugin:
    @hookimpl
    def qamesh_register_engines(self) -> list[EngineAdapter]:
        return [_ExternalCustomEngine()]


def test_default_registry_discovers_dummy_entrypoint() -> None:
    registry = build_default_registry(load_entrypoints=True)
    names = [meta.name for meta in registry.list_engines()]
    assert "dummy" in names


def test_external_plugin_runs_without_modifying_core(
    tmp_config: Any,
    sqlite_store: SQLiteStore,
) -> None:
    registry = PluginRegistry()
    registry.register_plugin(_ExternalPlugin(), name="external")

    runner = ExecutionRunner(config=tmp_config, registry=registry, store=sqlite_store)
    run_record, events = runner.run(engines=["custom_ext"], suite_name="ext-smoke")

    assert run_record.status == RunStatus.PASSED
    assert run_record.total_events == 1
    assert events[0].engine_name == "custom_ext"
    assert sqlite_store.list_events(run_record.run_id)[0].test_case == "test_external_endpoint"


def test_registry_rejects_duplicate_and_invalid_engines() -> None:
    registry = PluginRegistry()
    registry.register_engine(_ExternalCustomEngine())

    with pytest.raises(PluginRegistryError):
        registry.register_engine(_ExternalCustomEngine())

    with pytest.raises(PluginRegistryError):
        registry.register_engine("not-an-adapter")  # type: ignore[arg-type]

    with pytest.raises(PluginRegistryError):
        registry.get_engine("missing")


def test_session_lock_manager_enforces_exclusive_ownership() -> None:
    locks = SessionLockManager()
    with locks.hold("ios-sim-1", "agent-a"):
        assert locks.current_owner("ios-sim-1") == "agent-a"
        with pytest.raises(SessionLockError):
            locks.acquire("ios-sim-1", "agent-b")
    assert locks.current_owner("ios-sim-1") is None
