"""Reusable contract verification helpers for external QAMesh plugin authors."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from qamesh.core.config import ExecutionConfig, QAMeshConfig, StorageConfig
from qamesh.core.contracts import (
    EngineAdapter,
    EngineContext,
    EngineResult,
    ExecutionRequest,
    NotificationPayload,
    NotifierPlugin,
)
from qamesh.core.events import (
    EVENT_SCHEMA_VERSION,
    EventSchemaV1,
    EventStatus,
    RunRecord,
    RunStatus,
    new_trace_id,
)
from qamesh.core.execution import ExecutionRunner, SessionLockManager
from qamesh.core.plugins import PluginRegistry
from qamesh.core.storage import SQLiteStore


def verify_engine_adapter_contract(
    adapter: EngineAdapter,
    *,
    sample_options: dict[str, Any] | None = None,
    invalid_options: dict[str, Any] | None = None,
    artifacts_dir: Path | None = None,
    check_sqlite_roundtrip: bool = True,
) -> EngineResult:
    """Assert a custom EngineAdapter fulfills QAMesh lifecycle, event, and storage contracts."""
    if not isinstance(adapter, EngineAdapter):
        raise AssertionError(f"{adapter!r} does not satisfy the EngineAdapter protocol")

    meta = adapter.metadata
    if not meta.name or not meta.version:
        raise AssertionError("EngineAdapter metadata must define non-empty name and version")

    options = dict(sample_options or {})
    adapter.validate_config(options)

    if invalid_options is not None:
        try:
            adapter.validate_config(invalid_options)
        except Exception:
            pass
        else:
            raise AssertionError("validate_config() did not reject invalid_options")

    with tempfile.TemporaryDirectory(prefix="qamesh-sdk-") as tmp:
        root = Path(tmp)
        resolved_artifacts = artifacts_dir or (root / "artifacts")
        resolved_artifacts.mkdir(parents=True, exist_ok=True)
        emitted: list[EventSchemaV1] = []
        ctx = EngineContext(
            run_id="sdk-contract-run",
            trace_id=new_trace_id(),
            project_name="sdk-contract-project",
            environment="test",
            artifacts_dir=resolved_artifacts,
            on_event=emitted.append,
            session_locks=SessionLockManager(),
        )
        req = ExecutionRequest(
            run_id=ctx.run_id,
            trace_id=ctx.trace_id,
            suite_name="sdk-contract-suite",
            environment=ctx.environment,
            options=options,
        )

        adapter.setup(ctx)
        try:
            result = adapter.execute(req, ctx)
        finally:
            adapter.teardown(ctx)

        if result.engine_name != meta.name:
            raise AssertionError(
                f"EngineResult.engine_name '{result.engine_name}' != '{meta.name}'"
            )
        if not result.events:
            raise AssertionError("EngineAdapter.execute() must emit at least one EventSchemaV1")

        for ev in result.events:
            validated = EventSchemaV1.model_validate(ev.model_dump(mode="python"))
            if validated.schema_version != EVENT_SCHEMA_VERSION:
                raise AssertionError(f"Invalid schema_version: {validated.schema_version}")
            if validated.run_id != ctx.run_id or validated.trace_id != ctx.trace_id:
                raise AssertionError("Event run_id/trace_id mismatch with ExecutionRequest")
            for ref in validated.evidence:
                if not Path(ref.path).is_file():
                    raise AssertionError(f"Evidence path does not exist: {ref.path}")

        if check_sqlite_roundtrip:
            registry = PluginRegistry()
            registry.register_engine(adapter)
            cfg = QAMeshConfig(
                project_name="sdk-roundtrip",
                storage=StorageConfig(sqlite_path=root / "sdk.db"),
                execution=ExecutionConfig(artifacts_dir=root / "runner-artifacts"),
            )
            store = SQLiteStore(cfg.storage.sqlite_path)
            try:
                runner = ExecutionRunner(config=cfg, registry=registry, store=store)
                run_rec, events = runner.run(
                    engines=[meta.name],
                    engine_options_override={meta.name: options},
                )
                persisted = store.list_events(run_rec.run_id)
                if len(persisted) != len(events):
                    raise AssertionError("SQLiteStore persisted event count mismatch")
            finally:
                store.close()

        return result


def verify_notifier_plugin_contract(
    notifier: NotifierPlugin,
    *,
    sample_config: dict[str, Any] | None = None,
    invalid_config: dict[str, Any] | None = None,
    sample_payload: NotificationPayload | None = None,
) -> None:
    """Assert that a custom NotifierPlugin fulfills QAMesh metadata and notification contracts."""
    if not isinstance(notifier, NotifierPlugin):
        raise AssertionError(f"{notifier!r} does not satisfy the NotifierPlugin protocol")

    meta = notifier.metadata
    if not meta.name or not meta.version:
        raise AssertionError("NotifierMetadata must define non-empty name and version")

    cfg = dict(sample_config or {})
    notifier.validate_config(cfg)

    if invalid_config is not None:
        try:
            notifier.validate_config(invalid_config)
        except Exception:
            pass
        else:
            raise AssertionError("validate_config() did not reject invalid_config")

    payload = sample_payload
    if payload is None:
        trace_id = new_trace_id()
        run = RunRecord(
            run_id="sdk-notify-run",
            project_name="sdk-project",
            environment="test",
            engines=["dummy"],
            status=RunStatus.FAILED,
            trace_id=trace_id,
            total_events=1,
            passed_events=0,
            failed_events=1,
        )
        ev = EventSchemaV1(
            run_id=run.run_id,
            trace_id=trace_id,
            engine_name="dummy",
            layer=meta and "core",  # type: ignore[arg-type]
            suite_name="default",
            test_case="test_sdk_notify_sample",
            status=EventStatus.FAILED,
        )
        payload = NotificationPayload(run=run, events=(ev,), config=cfg)

    notifier.notify(payload)
