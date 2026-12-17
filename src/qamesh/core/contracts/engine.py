"""Engine adapter protocol and execution lifecycle data contracts."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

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

    def emit(self, event: EventSchemaV1) -> None:
        """Emit an event incrementally during execution if a callback is attached."""
        if self.on_event is not None:
            self.on_event(event)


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
