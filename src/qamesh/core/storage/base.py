"""Abstract storage protocol decoupling QAMesh execution from concrete databases."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol, TypedDict, runtime_checkable

from qamesh.core.events.schema_v1 import EventSchemaV1, EvidenceRef, RunRecord


@dataclass(frozen=True, slots=True)
class EventPage:
    """One stable page of matching events and an opaque continuation cursor."""

    items: tuple[EventSchemaV1, ...]
    next_cursor: str | None
    total_count: int


class RunAggregateLayer(TypedDict):
    layer: str
    total: int
    passed: int
    failed: int
    skipped: int
    error: int
    warn: int
    duration_ms: float


class RunEventFacets(TypedDict):
    tags: list[str]
    owners: list[str]
    priorities: list[str]
    modules: list[str]
    features: list[str]
    layers: list[str]
    engines: list[str]


class RunAggregateSummary(TypedDict):
    layers: list[RunAggregateLayer]
    evidence_count: int
    evidence_by_kind: dict[str, int]
    event_facets: RunEventFacets


class StorageError(Exception):
    """Raised when persistence initialization, writes, or queries fail."""


@runtime_checkable
class RunStore(Protocol):
    """Repository protocol for persisting and querying QAMesh runs and events."""

    def initialize(self) -> None:
        """Ensure underlying tables and migrations are ready."""
        ...

    def create_run(self, run: RunRecord) -> None:
        """Persist a new RunRecord."""
        ...

    def update_run(self, run: RunRecord) -> None:
        """Update an existing RunRecord with final counts and status."""
        ...

    def save_events(self, events: Sequence[EventSchemaV1]) -> None:
        """Persist normalized execution events and their evidence references."""
        ...

    def get_run(self, run_id: str) -> RunRecord | None:
        """Fetch a RunRecord by ID, or None if it does not exist."""
        ...

    def list_runs(self, limit: int = 20) -> list[RunRecord]:
        """List recent runs in reverse chronological order."""
        ...

    def list_events(self, run_id: str) -> list[EventSchemaV1]:
        """List all persisted events for a given run ordered chronologically."""
        ...

    def get_run_aggregate_summary(self, run_id: str) -> RunAggregateSummary:
        """Return compact layer, evidence, and filter-facet aggregates for a run."""
        ...

    def list_events_page(
        self,
        run_id: str,
        *,
        limit: int = 100,
        cursor: str | None = None,
        statuses: Sequence[str] = (),
        tags: Sequence[str] = (),
        owners: Sequence[str] = (),
        priorities: Sequence[str] = (),
        modules: Sequence[str] = (),
        features: Sequence[str] = (),
        layers: Sequence[str] = (),
        engines: Sequence[str] = (),
        event_id: str | None = None,
        query: str | None = None,
        include_total: bool = True,
        include_evidence: bool = True,
        order_retries: bool = False,
    ) -> EventPage:
        """Fetch a bounded cursor page with database-side filters."""
        ...

    def list_runs_by_trace(self, trace_id: str) -> list[RunRecord]:
        """List all persisted runs sharing a W3C trace_id ordered chronologically."""
        ...

    def list_events_by_trace(self, trace_id: str) -> list[EventSchemaV1]:
        """List all persisted events sharing a W3C trace_id ordered chronologically."""
        ...

    def get_event(self, event_id: str) -> EventSchemaV1 | None:
        """Fetch a single EventSchemaV1 by event_id, or None if missing."""
        ...

    def get_evidence(self, evidence_id: str) -> EvidenceRef | None:
        """Fetch a single EvidenceRef by evidence_id, or None if missing."""
        ...

    def close(self) -> None:
        """Release any open database connections."""
        ...
