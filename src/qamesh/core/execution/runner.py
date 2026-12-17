"""Core execution orchestrator coordinating engines, persistence, and notifiers."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, datetime

from qamesh.core.config.models import QAMeshConfig
from qamesh.core.contracts.engine import (
    EngineAdapter,
    EngineContext,
    EngineResult,
    ExecutionRequest,
)
from qamesh.core.contracts.notifier import NotificationPayload
from qamesh.core.events.schema_v1 import (
    EventSchemaV1,
    EventStatus,
    ExecutionError,
    RunRecord,
    RunStatus,
    new_trace_id,
)
from qamesh.core.events.trace import is_valid_trace_id
from qamesh.core.execution.context import new_run_id, prepare_artifacts_dir
from qamesh.core.execution.locks import SessionLockManager
from qamesh.core.plugins.registry import PluginRegistry
from qamesh.core.storage.base import RunStore

logger = logging.getLogger("qamesh.runner")


class ExecutionRunnerError(Exception):
    """Raised when pre-flight engine selection or configuration fails."""


class ExecutionRunner:
    """Runs registered EngineAdapters and persists standardized EventSchemaV1 evidence."""

    def __init__(
        self,
        config: QAMeshConfig,
        registry: PluginRegistry,
        store: RunStore,
        session_locks: SessionLockManager | None = None,
    ) -> None:
        self._config = config
        self._registry = registry
        self._store = store
        self._session_locks = session_locks or SessionLockManager()

    def resolve_engines(
        self,
        requested: Sequence[str] | None = None,
        engine_options_override: dict[str, dict[str, object]] | None = None,
    ) -> list[EngineAdapter]:
        """Resolve and validate the ordered list of EngineAdapters to execute."""
        if requested:
            target_names = list(requested)
        elif self._config.engines:
            target_names = [name for name, cfg in self._config.engines.items() if cfg.enabled]
        else:
            registered = [meta.name for meta in self._registry.list_engines()]
            available = ", ".join(registered) or "(none)"
            raise ExecutionRunnerError(
                "No engines specified and none configured in qamesh.yaml. "
                f"Pass --engine <name> (available: {available}) or configure 'engines:'."
            )

        if not target_names:
            raise ExecutionRunnerError("No enabled engines available for execution")

        adapters: list[EngineAdapter] = []
        for name in target_names:
            adapter = self._registry.get_engine(name)
            engine_cfg = self._config.engines.get(name)
            options: dict[str, object] = dict(engine_cfg.options) if engine_cfg else {}
            if engine_options_override and name in engine_options_override:
                options.update(engine_options_override[name])
            adapter.validate_config(options)
            adapters.append(adapter)
        return adapters

    def run(
        self,
        engines: Sequence[str] | None = None,
        suite_name: str = "default",
        test_filters: Sequence[str] = (),
        timeout_seconds: float | None = None,
        engine_options_override: dict[str, dict[str, object]] | None = None,
        trace_id: str | None = None,
    ) -> tuple[RunRecord, list[EventSchemaV1]]:
        """Execute selected engines, persist events, and notify configured plugins."""
        if trace_id is not None and not is_valid_trace_id(trace_id):
            raise ExecutionRunnerError(
                f"Invalid W3C trace_id '{trace_id}': must be 32 non-zero lowercase hex chars"
            )
        self._store.initialize()
        adapters = self.resolve_engines(
            engines,
            engine_options_override=engine_options_override,
        )
        run_id = new_run_id()
        resolved_trace_id = trace_id if trace_id is not None else new_trace_id()
        started_at = datetime.now(UTC)
        run_artifacts_dir = prepare_artifacts_dir(self._config.execution.artifacts_dir, run_id)

        initial_run = RunRecord(
            run_id=run_id,
            project_name=self._config.project_name,
            environment=self._config.environment,
            engines=[adapter.metadata.name for adapter in adapters],
            status=RunStatus.RUNNING,
            trace_id=resolved_trace_id,
            started_at=started_at,
        )
        self._store.create_run(initial_run)

        all_events: list[EventSchemaV1] = []
        saw_engine_crash = False

        for adapter in adapters:
            name = adapter.metadata.name
            engine_cfg = self._config.engines.get(name)
            merged_options: dict[str, object] = dict(engine_cfg.options) if engine_cfg else {}
            if engine_options_override and name in engine_options_override:
                merged_options.update(engine_options_override[name])

            adapter.validate_config(merged_options)
            engine_artifacts = run_artifacts_dir / name
            engine_artifacts.mkdir(parents=True, exist_ok=True)

            emitted_ids: set[str] = set()

            def _on_event(event: EventSchemaV1, seen: set[str] = emitted_ids) -> None:
                seen.add(event.event_id)
                self._store.save_events([event])

            context = EngineContext(
                run_id=run_id,
                trace_id=resolved_trace_id,
                project_name=self._config.project_name,
                environment=self._config.environment,
                artifacts_dir=engine_artifacts,
                on_event=_on_event,
                session_locks=self._session_locks,
            )
            request = ExecutionRequest(
                run_id=run_id,
                trace_id=resolved_trace_id,
                suite_name=suite_name,
                test_filters=tuple(test_filters),
                environment=self._config.environment,
                timeout_seconds=(
                    timeout_seconds
                    if timeout_seconds is not None
                    else self._config.execution.default_timeout_seconds
                ),
                options=merged_options,
            )

            engine_events: list[EventSchemaV1] = []
            try:
                adapter.setup(context)
                result: EngineResult = adapter.execute(request, context)
                engine_events.extend(result.events)
                if result.status == RunStatus.ERROR:
                    saw_engine_crash = True
            except Exception as exc:
                saw_engine_crash = True
                logger.exception("Engine '%s' raised an unhandled error", name)
                crash_event = EventSchemaV1(
                    run_id=run_id,
                    trace_id=resolved_trace_id,
                    engine_name=name,
                    layer=adapter.metadata.layer,
                    suite_name=suite_name,
                    test_case=f"{name}::lifecycle",
                    status=EventStatus.ERROR,
                    environment=self._config.environment,
                    error=ExecutionError(
                        error_type=type(exc).__name__,
                        message=str(exc) or "Unhandled engine error",
                    ),
                )
                engine_events.append(crash_event)
            finally:
                try:
                    adapter.teardown(context)
                except Exception:
                    logger.exception("Teardown failed for engine '%s'", name)

            unsaved = [ev for ev in engine_events if ev.event_id not in emitted_ids]
            if unsaved:
                self._store.save_events(unsaved)
            all_events.extend(engine_events)

            if self._config.execution.fail_fast and any(
                ev.status in (EventStatus.FAILED, EventStatus.ERROR) for ev in engine_events
            ):
                break

        ended_at = datetime.now(UTC)
        final_run = self._summarize_run(initial_run, all_events, ended_at, saw_engine_crash)
        self._store.update_run(final_run)
        self._dispatch_notifications(final_run, all_events)
        return final_run, all_events

    @staticmethod
    def _summarize_run(
        initial: RunRecord,
        events: Sequence[EventSchemaV1],
        ended_at: datetime,
        saw_engine_crash: bool,
    ) -> RunRecord:
        passed = sum(1 for ev in events if ev.status == EventStatus.PASSED)
        failed = sum(1 for ev in events if ev.status == EventStatus.FAILED)
        skipped = sum(1 for ev in events if ev.status == EventStatus.SKIPPED)
        errored = sum(1 for ev in events if ev.status == EventStatus.ERROR)

        if saw_engine_crash or errored > 0:
            status = RunStatus.ERROR
        elif failed > 0:
            status = RunStatus.FAILED
        else:
            status = RunStatus.PASSED

        duration_ms = round(max(0.0, (ended_at - initial.started_at).total_seconds() * 1000.0), 3)
        return initial.model_copy(
            update={
                "status": status,
                "ended_at": ended_at,
                "duration_ms": duration_ms,
                "total_events": len(events),
                "passed_events": passed,
                "failed_events": failed,
                "skipped_events": skipped,
                "error_events": errored,
            }
        )

    def _dispatch_notifications(
        self,
        run: RunRecord,
        events: Sequence[EventSchemaV1],
    ) -> None:
        events_tuple = tuple(events)
        for meta in self._registry.list_notifiers():
            cfg = self._config.notifiers.get(meta.name)
            if cfg is None or not cfg.enabled:
                continue
            notifier = self._registry.get_notifier(meta.name)
            options = dict(cfg.options)
            payload = NotificationPayload(
                run=run,
                events=events_tuple,
                config=options,
            )
            try:
                notifier.validate_config(options)
                notifier.notify(payload)
            except Exception:
                logger.exception("Notifier '%s' failed; continuing cleanly", meta.name)
