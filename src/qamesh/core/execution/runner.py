"""Core execution orchestrator coordinating engines, persistence, and notifiers."""

from __future__ import annotations

import logging
import os
import signal
import socket
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

from qamesh.core.config.loader import redact_text
from qamesh.core.config.models import QAMeshConfig
from qamesh.core.contracts.engine import (
    EngineAdapter,
    EngineContext,
    EngineResult,
    ExecutionRequest,
)
from qamesh.core.contracts.notifier import NotificationPayload
from qamesh.core.events.provenance import detect_run_provenance
from qamesh.core.events.redaction import redact_event, redact_run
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
from qamesh.core.execution.isolated_worker import (
    ProcessIsolationUnsupportedError,
    run_engine_in_isolated_process,
    validate_process_isolation_request,
)
from qamesh.core.execution.locks import SessionLockManager
from qamesh.core.execution.worker_guard import ACTIVE_WORKER_GUARD
from qamesh.core.plugins.registry import PluginRegistry
from qamesh.core.storage.base import RunStore, StorageError
from qamesh.notifiers.common import NotifierTrigger, should_notify

logger = logging.getLogger("qamesh.runner")


class ExecutionRunnerError(Exception):
    """Raised when pre-flight engine selection or configuration fails."""


class ExecutionConflictError(ExecutionRunnerError):
    """Raised when an unresolved worker from an earlier run still holds engine resources."""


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
        if session_locks is not None:
            self._session_locks = session_locks
        else:
            lock_dir = Path(config.execution.artifacts_dir).parent / ".locks"
            self._session_locks = SessionLockManager(lock_dir=lock_dir)

    @staticmethod
    def _deep_merge_options(
        base: Mapping[str, object],
        override: Mapping[str, object],
    ) -> dict[str, object]:
        """Recursively merge engine option dicts without clobbering nested mappings."""
        merged: dict[str, object] = dict(base)
        for key, value in override.items():
            existing = merged.get(key)
            if isinstance(existing, Mapping) and isinstance(value, Mapping):
                merged[key] = ExecutionRunner._deep_merge_options(
                    cast(Mapping[str, object], existing),
                    cast(Mapping[str, object], value),
                )
            else:
                merged[key] = value
        return merged

    def _resolve_engine_specs(
        self,
        requested: Sequence[str] | None = None,
        engine_options_override: dict[str, dict[str, object]] | None = None,
    ) -> list[tuple[EngineAdapter, dict[str, object]]]:
        """Resolve enabled EngineAdapters and merge/validate options once per engine."""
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

        specs: list[tuple[EngineAdapter, dict[str, object]]] = []
        for name in target_names:
            adapter = self._registry.get_engine(name)
            engine_cfg = self._config.engines.get(name)
            base_options: dict[str, object] = (
                cast(dict[str, object], dict(engine_cfg.options)) if engine_cfg else {}
            )
            if engine_options_override and name in engine_options_override:
                options = self._deep_merge_options(base_options, engine_options_override[name])
            else:
                options = base_options
            adapter.validate_config(options)
            specs.append((adapter, options))
        return specs

    def resolve_engines(
        self,
        requested: Sequence[str] | None = None,
        engine_options_override: dict[str, dict[str, object]] | None = None,
    ) -> list[EngineAdapter]:
        """Resolve and validate the ordered list of EngineAdapters to execute."""
        return [
            adapter
            for adapter, _ in self._resolve_engine_specs(
                requested=requested,
                engine_options_override=engine_options_override,
            )
        ]

    def _resolve_enabled_providers(self) -> dict[str, tuple[object, dict[str, object]]]:
        """Resolve and validate only explicitly enabled opt-in AI/vision providers."""
        resolved: dict[str, tuple[object, dict[str, object]]] = {}
        for name, cfg in self._config.providers.items():
            if not cfg.enabled:
                continue
            provider = self._registry.get_provider(name)
            opts: dict[str, object] = cast(dict[str, object], dict(cfg.options))
            if cfg.model is not None and "model" not in opts:
                opts["model"] = cfg.model
            provider.validate_config(opts)
            resolved[name] = (provider, opts)
        return resolved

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
        recover_fn = getattr(self._store, "recover_stale_runs", None)
        if callable(recover_fn):
            with suppress(StorageError):
                recover_fn()
        engine_specs = self._resolve_engine_specs(
            requested=engines,
            engine_options_override=engine_options_override,
        )
        enabled_providers = self._resolve_enabled_providers()
        effective_timeout = (
            timeout_seconds
            if timeout_seconds is not None
            else self._config.execution.default_timeout_seconds
        )
        adapter_isolated: set[str] = set()
        if (
            self._config.execution.worker_isolation == "process"
            or self._config.execution.isolated_engines
        ):
            session_locks_obj: Any = self._session_locks
            if not isinstance(session_locks_obj, SessionLockManager):
                raise ExecutionRunnerError(
                    f"Session lock implementation '{type(session_locks_obj).__name__}' is not "
                    "process-safe; isolated execution requires file-backed SessionLockManager."
                )
            for adapter, merged_opts in engine_specs:
                eng_name = adapter.metadata.name
                if (
                    self._config.execution.worker_isolation == "process"
                    or eng_name in self._config.execution.isolated_engines
                ):
                    try:
                        validate_process_isolation_request(
                            adapter=adapter,
                            request=ExecutionRequest(
                                run_id="preflight",
                                trace_id="a" * 32,
                                suite_name=suite_name,
                                test_filters=tuple(test_filters),
                                environment=self._config.environment,
                                timeout_seconds=max(0.001, effective_timeout),
                                options=merged_opts,
                            ),
                            ai_providers=enabled_providers,
                        )
                    except (ProcessIsolationUnsupportedError, ValueError) as exc:
                        raise ExecutionRunnerError(str(exc)) from exc
                    adapter_isolated.add(eng_name)

        for adapter, _ in engine_specs:
            conflict = ACTIVE_WORKER_GUARD.find_active_conflict(adapter.metadata.name, adapter)
            if conflict is not None:
                raise ExecutionConflictError(
                    f"Cannot execute engine '{adapter.metadata.name}': previous worker from run "
                    f"'{conflict.run_id}' is still stopping or completing deferred teardown."
                )

        run_id = new_run_id()
        resolved_trace_id = trace_id if trace_id is not None else new_trace_id()
        started_at = datetime.now(UTC)
        deadline_at = started_at + timedelta(seconds=effective_timeout)
        deadline_monotonic = time.monotonic() + effective_timeout
        run_artifacts_dir = prepare_artifacts_dir(self._config.execution.artifacts_dir, run_id)

        initial_run = RunRecord(
            run_id=run_id,
            project_name=self._config.project_name,
            environment=self._config.environment,
            engines=[adapter.metadata.name for adapter, _ in engine_specs],
            status=RunStatus.RUNNING,
            trace_id=resolved_trace_id,
            started_at=started_at,
            provenance=detect_run_provenance(),
            metadata={
                "pid": os.getpid(),
                "hostname": socket.gethostname(),
                "deadline_at": deadline_at.isoformat(),
                "timeout_seconds": effective_timeout,
            },
        )
        self._store.create_run(initial_run)

        all_events: list[EventSchemaV1] = []
        run_shared_state: dict[str, Any] = {}
        saw_engine_crash = False
        unresolved_workers: list[str] = []
        teardown_pending: list[str] = []
        termination_modes: dict[str, str] = {}
        active_contexts: list[EngineContext] = []
        prev_sigterm: Any = None
        installed_sigterm = False
        sigterm_event = threading.Event()
        sigterm_signum: list[int] = []
        if threading.current_thread() is threading.main_thread() and hasattr(signal, "SIGTERM"):

            def _handle_sigterm(signum: int, _frame: Any) -> None:
                # Defer raising KeyboardInterrupt out of raw CPython signal frames so
                # Condition/Event acquire-restore locks are never left unlocked on Python 3.14+.
                if not sigterm_signum:
                    sigterm_signum.append(signum)
                sigterm_event.set()
                for active_ctx in list(active_contexts):
                    active_ctx.trigger_cancel()

            prev_sigterm = signal.getsignal(signal.SIGTERM)
            signal.signal(signal.SIGTERM, _handle_sigterm)
            installed_sigterm = True

        try:
            for adapter, merged_options in engine_specs:
                if sigterm_event.is_set():
                    sig = sigterm_signum[0] if sigterm_signum else int(signal.SIGTERM)
                    raise KeyboardInterrupt(f"Execution terminated by signal {sig}")
                name = adapter.metadata.name
                engine_artifacts = run_artifacts_dir / name
                engine_artifacts.mkdir(parents=True, exist_ok=True)

                emit_lock = threading.Lock()
                seen_ids: set[str] = set()
                engine_events: list[EventSchemaV1] = []
                closed_event = threading.Event()

                def _record_event(
                    event: EventSchemaV1,
                    lock: threading.Lock = emit_lock,
                    seen: set[str] = seen_ids,
                    target: list[EventSchemaV1] = engine_events,
                    closed_flag: threading.Event | None = None,
                ) -> None:
                    safe_ev = redact_event(event, sanitize_paths=True)
                    with lock:
                        if closed_flag is not None and closed_flag.is_set():
                            return
                        if safe_ev.event_id in seen:
                            return
                        seen.add(safe_ev.event_id)
                        target.append(safe_ev)
                        self._store.save_events([safe_ev])

                def _on_event(
                    event: EventSchemaV1,
                    rec: Callable[..., None] = _record_event,
                    closed_flag: threading.Event = closed_event,
                ) -> None:
                    rec(event, closed_flag=closed_flag)

                def _has_any_error(
                    events_list: list[EventSchemaV1] = engine_events,
                    lock: threading.Lock = emit_lock,
                ) -> bool:
                    with lock:
                        return any(ev.status == EventStatus.ERROR for ev in events_list)

                def _has_terminal_error(
                    error_type: str,
                    test_case_suffix: str,
                    events_list: list[EventSchemaV1] = engine_events,
                    lock: threading.Lock = emit_lock,
                ) -> bool:
                    with lock:
                        return any(
                            ev.status == EventStatus.ERROR
                            and ev.error is not None
                            and (
                                ev.error.error_type == error_type
                                or ev.test_case.endswith(test_case_suffix)
                            )
                            for ev in events_list
                        )

                remaining = deadline_monotonic - time.monotonic()
                if remaining <= 0.0:
                    saw_engine_crash = True
                    timeout_event = EventSchemaV1(
                        run_id=run_id,
                        trace_id=resolved_trace_id,
                        engine_name=name,
                        layer=adapter.metadata.layer,
                        suite_name=suite_name,
                        test_case=f"{name}::timeout",
                        status=EventStatus.ERROR,
                        environment=self._config.environment,
                        error=ExecutionError(
                            error_type="TimeoutError",
                            message=(
                                f"Run timeout of {effective_timeout:.2f}s expired before "
                                f"engine '{name}' could start"
                            ),
                        ),
                    )
                    with suppress(StorageError):
                        _record_event(timeout_event)
                    all_events.extend(engine_events)
                    break

                context = EngineContext(
                    run_id=run_id,
                    trace_id=resolved_trace_id,
                    project_name=self._config.project_name,
                    environment=self._config.environment,
                    artifacts_dir=engine_artifacts,
                    on_event=_on_event,
                    session_locks=self._session_locks,
                    shared_state=run_shared_state,
                    ai_providers=enabled_providers,
                    deadline_monotonic=deadline_monotonic,
                )
                active_contexts[:] = [context]
                request = ExecutionRequest(
                    run_id=run_id,
                    trace_id=resolved_trace_id,
                    suite_name=suite_name,
                    test_filters=tuple(test_filters),
                    environment=self._config.environment,
                    timeout_seconds=max(0.001, remaining),
                    options=merged_options,
                )

                grace_seconds = float(self._config.execution.cancel_grace_seconds)
                timed_out = False
                interrupted_here = False

                if name in adapter_isolated:
                    lock_dir_opt = getattr(self._session_locks, "_lock_dir", None)
                    try:
                        (
                            iso_status,
                            _,
                            err_tuple,
                            timed_out,
                            interrupted_here,
                            term_mode,
                        ) = run_engine_in_isolated_process(
                            adapter=adapter,
                            request=request,
                            context=context,
                            lock_dir=lock_dir_opt,
                            deadline_monotonic=deadline_monotonic,
                            grace_seconds=grace_seconds,
                            record_event=_record_event,
                            record_stream_event=_on_event,
                            closed_event=closed_event,
                        )
                        if term_mode != "normal":
                            termination_modes[name] = term_mode
                        if timed_out:
                            saw_engine_crash = True
                            if not _has_any_error():
                                timeout_event = EventSchemaV1(
                                    run_id=run_id,
                                    trace_id=resolved_trace_id,
                                    engine_name=name,
                                    layer=adapter.metadata.layer,
                                    suite_name=suite_name,
                                    test_case=f"{name}::timeout",
                                    status=EventStatus.ERROR,
                                    environment=self._config.environment,
                                    error=ExecutionError(
                                        error_type="TimeoutError",
                                        message=(
                                            f"Engine '{name}' exceeded timeout of "
                                            f"{request.timeout_seconds:.2f}s"
                                        ),
                                    ),
                                )
                                with suppress(StorageError):
                                    _record_event(timeout_event)
                        elif err_tuple is not None:
                            saw_engine_crash = True
                            err_type, err_msg = err_tuple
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
                                    error_type=err_type,
                                    message=redact_text(err_msg) or "Unhandled engine error",
                                ),
                            )
                            with suppress(StorageError):
                                _record_event(crash_event)
                        elif iso_status == RunStatus.ERROR:
                            saw_engine_crash = True
                    except KeyboardInterrupt:
                        interrupted_here = True
                        saw_engine_crash = True
                        if not _has_terminal_error("KeyboardInterrupt", "::interrupted"):
                            interrupted_event = EventSchemaV1(
                                run_id=run_id,
                                trace_id=resolved_trace_id,
                                engine_name=name,
                                layer=adapter.metadata.layer,
                                suite_name=suite_name,
                                test_case=f"{name}::interrupted",
                                status=EventStatus.ERROR,
                                environment=self._config.environment,
                                error=ExecutionError(
                                    error_type="KeyboardInterrupt",
                                    message=f"Execution of engine '{name}' was interrupted",
                                ),
                            )
                            with suppress(StorageError):
                                _record_event(interrupted_event)
                        raise
                    finally:
                        active_contexts.clear()
                        closed_event.set()
                        context.mark_finalized()
                        with emit_lock:
                            all_events.extend(engine_events)

                    if interrupted_here or timed_out:
                        break
                    if self._config.execution.fail_fast and any(
                        ev.status in (EventStatus.FAILED, EventStatus.ERROR) for ev in engine_events
                    ):
                        break
                    continue

                worker_done = threading.Event()
                result_holder: list[EngineResult] = []
                exc_holder: list[BaseException] = []
                teardown_lock = threading.Lock()
                deferred_handoff = [False]
                teardown_done = threading.Event()

                def _run_adapter(
                    eng: EngineAdapter = adapter,
                    req: ExecutionRequest = request,
                    ctx: EngineContext = context,
                    done_evt: threading.Event = worker_done,
                    res_out: list[EngineResult] = result_holder,
                    exc_out: list[BaseException] = exc_holder,
                    td_lock: threading.Lock = teardown_lock,
                    handoff_flag: list[bool] = deferred_handoff,
                    td_done: threading.Event = teardown_done,
                ) -> None:
                    try:
                        eng.setup(ctx)
                        ctx.check_cancelled()
                        res = eng.execute(req, ctx)
                        res_out.append(res)
                    except BaseException as worker_exc:
                        exc_out.append(worker_exc)
                    finally:
                        done_evt.set()
                        run_deferred = False
                        with td_lock:
                            if handoff_flag[0]:
                                run_deferred = True
                        if run_deferred:
                            try:
                                eng.teardown(ctx)
                            except Exception:
                                logger.exception(
                                    "Deferred teardown failed after worker exit for engine '%s'",
                                    eng.metadata.name,
                                )
                            finally:
                                td_done.set()
                                ACTIVE_WORKER_GUARD.release(
                                    eng.metadata.name, eng, run_id=req.run_id
                                )

                worker = threading.Thread(
                    target=_run_adapter,
                    name=f"qamesh-engine-{name}",
                    daemon=True,
                )
                ACTIVE_WORKER_GUARD.register(
                    name,
                    adapter,
                    run_id=run_id,
                    thread=worker,
                    teardown_done=teardown_done,
                )
                worker.start()

                try:
                    while True:
                        if sigterm_event.is_set():
                            sig = sigterm_signum[0] if sigterm_signum else int(signal.SIGTERM)
                            raise KeyboardInterrupt(f"Execution terminated by signal {sig}")
                        if worker_done.wait(timeout=0.05):
                            break
                        if time.monotonic() >= deadline_monotonic:
                            timed_out = True
                            context.trigger_cancel()
                            break
                    if sigterm_event.is_set():
                        sig = sigterm_signum[0] if sigterm_signum else int(signal.SIGTERM)
                        raise KeyboardInterrupt(f"Execution terminated by signal {sig}")

                    if timed_out:
                        worker.join(timeout=grace_seconds)
                        closed_event.set()
                        context.mark_finalized()
                        if result_holder:
                            res = result_holder[0]
                            for ev in res.events:
                                _record_event(ev)
                        saw_engine_crash = True
                        if not _has_any_error():
                            timeout_event = EventSchemaV1(
                                run_id=run_id,
                                trace_id=resolved_trace_id,
                                engine_name=name,
                                layer=adapter.metadata.layer,
                                suite_name=suite_name,
                                test_case=f"{name}::timeout",
                                status=EventStatus.ERROR,
                                environment=self._config.environment,
                                error=ExecutionError(
                                    error_type="TimeoutError",
                                    message=(
                                        f"Engine '{name}' exceeded timeout of "
                                        f"{request.timeout_seconds:.2f}s"
                                    ),
                                ),
                            )
                            with suppress(StorageError):
                                _record_event(timeout_event)
                    elif exc_holder:
                        worker.join(timeout=0.5)
                        raised_exc = exc_holder[0]
                        if isinstance(raised_exc, KeyboardInterrupt):
                            raise KeyboardInterrupt from raised_exc
                        saw_engine_crash = True
                        logger.exception(
                            "Engine '%s' raised an unhandled error", name, exc_info=raised_exc
                        )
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
                                error_type=type(raised_exc).__name__,
                                message=redact_text(str(raised_exc)) or "Unhandled engine error",
                            ),
                        )
                        with suppress(StorageError):
                            _record_event(crash_event)
                    elif result_holder:
                        worker.join(timeout=0.5)
                        result = result_holder[0]
                        for ev in result.events:
                            _record_event(ev)
                        if result.status == RunStatus.ERROR:
                            saw_engine_crash = True
                except KeyboardInterrupt:
                    interrupted_here = True
                    saw_engine_crash = True
                    context.trigger_cancel()
                    worker.join(timeout=grace_seconds)
                    closed_event.set()
                    context.mark_finalized()
                    if result_holder:
                        res = result_holder[0]
                        for ev in res.events:
                            with suppress(StorageError):
                                _record_event(ev)
                    if not _has_terminal_error("KeyboardInterrupt", "::interrupted"):
                        interrupted_event = EventSchemaV1(
                            run_id=run_id,
                            trace_id=resolved_trace_id,
                            engine_name=name,
                            layer=adapter.metadata.layer,
                            suite_name=suite_name,
                            test_case=f"{name}::interrupted",
                            status=EventStatus.ERROR,
                            environment=self._config.environment,
                            error=ExecutionError(
                                error_type="KeyboardInterrupt",
                                message=f"Execution of engine '{name}' was interrupted",
                            ),
                        )
                        with suppress(StorageError):
                            _record_event(interrupted_event)
                    raise
                finally:
                    with teardown_lock:
                        if worker_done.is_set() and worker.is_alive():
                            worker.join(timeout=0.2)
                        worker_still_active = not worker_done.is_set() or worker.is_alive()
                        if worker_still_active:
                            deferred_handoff[0] = True
                            closed_event.set()
                            context.mark_finalized()

                    if worker_still_active:
                        saw_engine_crash = True
                        unresolved_workers.append(name)
                        teardown_pending.append(name)
                        termination_modes[name] = "unresolved_worker_still_stopping"
                        logger.error(
                            "Engine '%s' worker failed to stop within %.2fs cancel grace; "
                            "execution remains unresolved and teardown is deferred until exit",
                            name,
                            grace_seconds,
                        )
                        if not _has_terminal_error(
                            "WorkerCancellationTimeoutError", "::worker_stall"
                        ):
                            stall_event = EventSchemaV1(
                                run_id=run_id,
                                trace_id=resolved_trace_id,
                                engine_name=name,
                                layer=adapter.metadata.layer,
                                suite_name=suite_name,
                                test_case=f"{name}::worker_stall",
                                status=EventStatus.ERROR,
                                environment=self._config.environment,
                                error=ExecutionError(
                                    error_type="WorkerCancellationTimeoutError",
                                    message=(
                                        f"Engine '{name}' did not stop within "
                                        f"{grace_seconds:.2f}s; worker still stopping and "
                                        "teardown deferred until exit."
                                    ),
                                ),
                            )
                            with suppress(StorageError):
                                _record_event(stall_event)
                    else:
                        if timed_out or interrupted_here:
                            termination_modes[name] = "cooperative_cancelled"
                        closed_event.set()
                        context.mark_finalized()
                        try:
                            adapter.teardown(context)
                        except Exception as teardown_exc:
                            saw_engine_crash = True
                            logger.exception("Teardown failed for engine '%s'", name)
                            teardown_event = EventSchemaV1(
                                run_id=run_id,
                                trace_id=resolved_trace_id,
                                engine_name=name,
                                layer=adapter.metadata.layer,
                                suite_name=suite_name,
                                test_case=f"{name}::teardown",
                                status=EventStatus.ERROR,
                                environment=self._config.environment,
                                error=ExecutionError(
                                    error_type=type(teardown_exc).__name__,
                                    message=(
                                        redact_text(str(teardown_exc)) or "Engine teardown failed"
                                    ),
                                ),
                            )
                            with suppress(StorageError):
                                _record_event(teardown_event)
                        finally:
                            teardown_done.set()
                            ACTIVE_WORKER_GUARD.release(name, adapter, run_id=run_id)
                    active_contexts.clear()
                    with emit_lock:
                        closed_event.set()
                        context.mark_finalized()
                        all_events.extend(engine_events)

                if interrupted_here or timed_out:
                    break
                if self._config.execution.fail_fast and any(
                    ev.status in (EventStatus.FAILED, EventStatus.ERROR) for ev in engine_events
                ):
                    break
        except KeyboardInterrupt:
            ended_at = datetime.now(UTC)
            safe_events = [redact_event(ev, sanitize_paths=True) for ev in all_events]
            interrupted_run = redact_run(
                self._summarize_run(
                    initial_run,
                    safe_events,
                    ended_at,
                    saw_engine_crash=True,
                    forced_status=RunStatus.INTERRUPTED,
                    unresolved_workers=unresolved_workers,
                    teardown_pending=teardown_pending,
                    termination_modes=termination_modes,
                )
            )
            try:
                self._store.update_run(interrupted_run)
            except StorageError:
                logger.exception("Failed to persist interrupted run state for '%s'", run_id)
            delivery_results = self._dispatch_notifications(interrupted_run, safe_events)
            interrupted_run = self._attach_notification_results(interrupted_run, delivery_results)
            if delivery_results:
                try:
                    self._store.update_run(interrupted_run)
                except StorageError:
                    logger.exception(
                        "Failed to persist notification results for interrupted run '%s'", run_id
                    )
            raise
        finally:
            if installed_sigterm and prev_sigterm is not None:
                signal.signal(signal.SIGTERM, prev_sigterm)

        ended_at = datetime.now(UTC)
        safe_events = [redact_event(ev, sanitize_paths=True) for ev in all_events]
        final_run = redact_run(
            self._summarize_run(
                initial_run,
                safe_events,
                ended_at,
                saw_engine_crash,
                unresolved_workers=unresolved_workers,
                teardown_pending=teardown_pending,
                termination_modes=termination_modes,
            )
        )
        self._store.update_run(final_run)
        delivery_results = self._dispatch_notifications(final_run, safe_events)
        final_run = self._attach_notification_results(final_run, delivery_results)
        if delivery_results:
            try:
                self._store.update_run(final_run)
            except StorageError:
                logger.exception("Failed to persist notification results for run '%s'", run_id)
        return final_run, safe_events

    @staticmethod
    def _summarize_run(
        initial: RunRecord,
        events: Sequence[EventSchemaV1],
        ended_at: datetime,
        saw_engine_crash: bool,
        *,
        forced_status: RunStatus | None = None,
        unresolved_workers: Sequence[str] = (),
        teardown_pending: Sequence[str] = (),
        termination_modes: Mapping[str, str] | None = None,
    ) -> RunRecord:
        passed = sum(1 for ev in events if ev.status == EventStatus.PASSED)
        failed = sum(1 for ev in events if ev.status == EventStatus.FAILED)
        skipped = sum(1 for ev in events if ev.status == EventStatus.SKIPPED)
        errored = sum(1 for ev in events if ev.status == EventStatus.ERROR)
        warn_count = sum(1 for ev in events if ev.status == EventStatus.WARN)

        if forced_status is not None:
            status = forced_status
        elif saw_engine_crash or errored > 0 or unresolved_workers:
            status = RunStatus.ERROR
        elif failed > 0:
            status = RunStatus.FAILED
        else:
            status = RunStatus.PASSED

        duration_ms = round(max(0.0, (ended_at - initial.started_at).total_seconds() * 1000.0), 3)
        meta = dict(initial.metadata)
        if warn_count > 0:
            meta["warn_events"] = warn_count
        if forced_status == RunStatus.INTERRUPTED:
            meta["interrupted"] = True
        if unresolved_workers:
            meta["execution_unresolved"] = True
            meta["workers_still_stopping"] = list(unresolved_workers)
            meta["teardown_pending"] = list(teardown_pending)
        if termination_modes:
            meta["termination_modes"] = dict(termination_modes)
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
                "metadata": meta,
            }
        )

    def _dispatch_notifications(
        self,
        run: RunRecord,
        events: Sequence[EventSchemaV1],
    ) -> list[dict[str, Any]]:
        safe_run = redact_run(run)
        events_tuple = tuple(redact_event(ev, sanitize_paths=True) for ev in events)
        results: list[dict[str, Any]] = []
        for meta in self._registry.list_notifiers():
            cfg = self._config.notifiers.get(meta.name)
            if cfg is None or not cfg.enabled:
                continue
            options = dict(cfg.options)
            started_at = datetime.now(UTC)
            start_time = time.monotonic()
            try:
                notifier = self._registry.get_notifier(meta.name)
                notifier.validate_config(options)
                notify_on = cast(NotifierTrigger, options.get("notify_on", "always"))
                if should_notify(safe_run, notify_on):
                    payload = NotificationPayload(
                        run=safe_run,
                        events=events_tuple,
                        config=options,
                    )
                    notifier.notify(payload)
                    status = "sent"
                else:
                    status = "skipped_by_policy"
                result: dict[str, Any] = {
                    "notifier": meta.name,
                    "status": status,
                    "started_at": started_at.isoformat(),
                    "duration_ms": round((time.monotonic() - start_time) * 1000.0, 3),
                }
            except Exception as exc:
                safe_error = redact_text(str(exc))
                logger.warning(
                    "Notifier '%s' failed (%s): %s",
                    meta.name,
                    type(exc).__name__,
                    safe_error,
                )
                result = {
                    "notifier": meta.name,
                    "status": "failed",
                    "started_at": started_at.isoformat(),
                    "duration_ms": round((time.monotonic() - start_time) * 1000.0, 3),
                    "error_type": type(exc).__name__,
                    "error": safe_error[:500] or "Notifier failed without an error message.",
                }
            results.append(result)
        return results

    @staticmethod
    def _attach_notification_results(
        run: RunRecord,
        results: Sequence[dict[str, Any]],
    ) -> RunRecord:
        """Attach sanitized notifier outcomes to run metadata for reports and consumers."""
        if not results:
            return run
        metadata = dict(run.metadata)
        metadata["notification_deliveries"] = [dict(result) for result in results]
        return run.model_copy(update={"metadata": metadata})
