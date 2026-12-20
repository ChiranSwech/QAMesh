"""Abstract storage protocol decoupling QAMesh execution from concrete databases."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from qamesh.core.events.schema_v1 import EventSchemaV1, EvidenceRef, RunRecord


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
