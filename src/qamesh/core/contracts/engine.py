"""Engine adapter protocol and execution lifecycle data contracts."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from contextlib import AbstractContextManager, suppress
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal, Protocol, cast, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from qamesh.core.contracts.ai import ModelProviderAdapter, VisionAnalyzer
from qamesh.core.events.schema_v1 import EventSchemaV1, LayerType, RunStatus

EventCallback = Callable[[EventSchemaV1], None]


@runtime_checkable
class SessionLock(Protocol):
    """Advisory session ownership contract for browser and device resources."""

    def acquire(self, resource_id: str, owner_id: str) -> None:
        """Acquire exclusive ownership of a named resource."""
        ...

    def release(self, resource_id: str, owner_id: str) -> None:
        """Release ownership held by owner_id."""
        ...

    def current_owner(self, resource_id: str) -> str | None:
        """Return the active owner ID if the resource is locked."""
        ...

    def hold(self, resource_id: str, owner_id: str) -> AbstractContextManager[None]:
        """Context manager guaranteeing acquisition and release of the lock."""
        ...


class EngineCapability(StrEnum):
    """Capabilities that an engine adapter can advertise."""

    EXECUTE = "execute"
    DISCOVER = "discover"
    TRACING = "tracing"
    SCREENSHOTS = "screenshots"
    ACCESSIBILITY = "accessibility"
    PERFORMANCE = "performance"
    AI_EVAL = "ai_eval"
    EXPLORATORY = "exploratory"


class EngineMetadata(BaseModel):
    """Descriptive metadata identifying an engine adapter plugin."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1, pattern=r"^[a-z][a-z0-9_-]*$")
    version: str = Field(min_length=1)
    layer: LayerType
    description: str = Field(min_length=1)
    capabilities: frozenset[EngineCapability] = Field(
        default_factory=lambda: frozenset({EngineCapability.EXECUTE})
    )


class ExecutionRequest(BaseModel):
    """Normalized request handed to an EngineAdapter for execution."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    run_id: str = Field(min_length=1)
    trace_id: str = Field(min_length=1)
    suite_name: str = "default"
    test_filters: tuple[str, ...] = ()
    environment: str = "local"
    timeout_seconds: float = Field(default=300.0, gt=0.0)
    options: dict[str, Any] = Field(default_factory=dict[str, Any])


@dataclass(slots=True)
class EngineContext:
    """Runtime context supplied by ExecutionRunner to an EngineAdapter."""

    run_id: str
    trace_id: str
    project_name: str
    environment: str
    artifacts_dir: Path
    on_event: EventCallback | None = None
    session_locks: SessionLock | None = None
    shared_state: dict[str, Any] = field(default_factory=dict[str, Any])
    ai_providers: dict[str, Any] = field(default_factory=dict[str, Any])
    cancel_event: threading.Event = field(default_factory=threading.Event)
    finalized_event: threading.Event = field(default_factory=threading.Event)
    deadline_monotonic: float | None = None
    _cancel_hooks: list[Callable[[], None]] = field(
        default_factory=list[Callable[[], None]], repr=False
    )
    _hook_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @property
    def is_finalized(self) -> bool:
        """Return True once the parent runner has closed or finalized this run context."""
        return self.finalized_event.is_set()

    @property
    def has_cancel_hooks(self) -> bool:
        """Return True if any cancellation cleanup hooks are registered on this context."""
        with self._hook_lock:
            return bool(self._cancel_hooks)

    def mark_finalized(self) -> None:
        """Mark the context finalized so late workers stop emitting or recording state."""
        self.finalized_event.set()
        self.cancel_event.set()

    def emit(self, event: EventSchemaV1) -> None:
        """Emit an event incrementally during execution if a callback is active."""
        if self.finalized_event.is_set():
            return
        if self.on_event is not None:
            self.on_event(event)

    def remaining_timeout(self, cap_seconds: float | None = None) -> float | None:
        """Return remaining seconds until run/engine deadline, optionally capped."""
        if self.deadline_monotonic is None:
            return cap_seconds
        rem = max(0.0, self.deadline_monotonic - time.monotonic())
        if cap_seconds is not None:
            return min(cap_seconds, rem)
        return rem

    def check_cancelled(self) -> None:
        """Raise InterruptedError or TimeoutError if cancellation/deadline triggered."""
        if self.cancel_event.is_set() or self.finalized_event.is_set():
            if self.deadline_monotonic is not None and time.monotonic() >= self.deadline_monotonic:
                raise TimeoutError("Execution exceeded configured timeout_seconds")
            raise InterruptedError("Execution was cancelled")
        if self.deadline_monotonic is not None and time.monotonic() >= self.deadline_monotonic:
            raise TimeoutError("Execution exceeded configured timeout_seconds")

    def register_cancel_hook(self, hook: Callable[[], None]) -> Callable[[], None]:
        """Register a thread-safe cleanup callback invoked on timeout or interruption."""
        already_cancelled = False
        with self._hook_lock:
            if self.cancel_event.is_set():
                already_cancelled = True
            else:
                self._cancel_hooks.append(hook)

        if already_cancelled:
            with suppress(Exception):
                hook()

            def _noop_unregister() -> None:
                return None

            return _noop_unregister

        def _unregister() -> None:
            with self._hook_lock:
                if hook in self._cancel_hooks:
                    self._cancel_hooks.remove(hook)

        return _unregister

    def trigger_cancel(self) -> None:
        """Signal cancellation and invoke all active process/transport cancel hooks."""
        self.cancel_event.set()
        with self._hook_lock:
            hooks = list(self._cancel_hooks)
        for hook in hooks:
            with suppress(Exception):
                hook()

    def resolve_ai_provider(
        self,
        name: str | None = None,
        *,
        kind: Literal["llm", "vision"] | None = None,
    ) -> tuple[ModelProviderAdapter | VisionAnalyzer, dict[str, Any]] | None:
        """Resolve an explicitly enabled AI/vision provider bound to this context."""
        candidates: list[tuple[str, Any]]
        if name is not None:
            if name not in self.ai_providers:
                return None
            candidates = [(name, self.ai_providers[name])]
        else:
            candidates = list(self.ai_providers.items())

        for _, entry in candidates:
            if isinstance(entry, tuple):
                entry_tuple = cast(tuple[object, object], entry)
                if len(entry_tuple) != 2:
                    continue
                provider_obj, opts_obj = entry_tuple
                opts: dict[str, Any] = (
                    dict(cast(dict[str, Any], opts_obj)) if isinstance(opts_obj, dict) else {}
                )
            else:
                provider_obj = entry
                opts = {}

            if kind == "llm" and isinstance(provider_obj, ModelProviderAdapter):
                return provider_obj, opts
            if kind == "vision" and isinstance(provider_obj, VisionAnalyzer):
                return provider_obj, opts
            if kind is None and isinstance(provider_obj, (ModelProviderAdapter, VisionAnalyzer)):
                return provider_obj, opts
        return None


class EngineResult(BaseModel):
    """Normalized result returned by an EngineAdapter execution."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    engine_name: str = Field(min_length=1)
    status: RunStatus
    events: list[EventSchemaV1] = Field(default_factory=list[EventSchemaV1])
    exit_code: int = 0
    summary: dict[str, Any] = Field(default_factory=dict[str, Any])


@runtime_checkable
class EngineAdapter(Protocol):
    """Contract implemented by every testing engine adapter in QAMesh."""

    @property
    def metadata(self) -> EngineMetadata:
        """Return immutable metadata describing this engine."""
        ...

    def validate_config(self, config: dict[str, Any]) -> None:
        """Validate engine-specific configuration options before setup."""
        ...

    def setup(self, context: EngineContext) -> None:
        """Prepare runtime resources prior to executing tests."""
        ...

    def execute(self, request: ExecutionRequest, context: EngineContext) -> EngineResult:
        """Run tests and return standardized EventSchemaV1 results."""
        ...

    def teardown(self, context: EngineContext) -> None:
        """Release runtime resources; always invoked even when execution fails."""
        ...
