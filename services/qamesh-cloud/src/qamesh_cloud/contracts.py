"""Versioned hosted-service payload contracts built on QAMesh's canonical event models."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict, model_validator

from qamesh.core.events.redaction import redact_event, redact_run
from qamesh.core.events.schema_v1 import EventSchemaV1, RunRecord, RunStatus

_EVIDENCE_URI_PREFIX = "qamesh-evidence://sha256/"


def opaque_evidence_path(evidence_id: str) -> str:
    """Return a stable, non-local path for an evidence reference sent to the hosted API."""
    digest = hashlib.sha256(evidence_id.encode("utf-8")).hexdigest()
    return f"{_EVIDENCE_URI_PREFIX}{digest}"


class RunUploadRequest(BaseModel):
    """Metadata-only upload for one completed run and its normalized events.

    Organization and project scope are intentionally absent. The server derives that scope from
    the authenticated membership or project credential and applies it to storage queries.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    run: RunRecord
    events: tuple[EventSchemaV1, ...]
    evidence_mode: Literal["metadata_only"] = "metadata_only"

    @model_validator(mode="after")
    def _validate_run_event_relationships(self) -> RunUploadRequest:
        if self.run.status is RunStatus.RUNNING:
            raise ValueError("Only completed runs can be uploaded.")

        event_ids: set[str] = set()
        evidence_ids: set[str] = set()
        for event in self.events:
            if event.run_id != self.run.run_id:
                raise ValueError("Every uploaded event must belong to the uploaded run.")
            if event.trace_id != self.run.trace_id:
                raise ValueError("Every uploaded event must use the uploaded run trace ID.")
            if event.event_id in event_ids:
                raise ValueError("Uploaded event IDs must be unique within a run.")
            event_ids.add(event.event_id)

            for evidence in event.evidence:
                if evidence.evidence_id in evidence_ids:
                    raise ValueError("Uploaded evidence IDs must be unique within a run.")
                evidence_ids.add(evidence.evidence_id)
                if evidence.path != opaque_evidence_path(evidence.evidence_id):
                    raise ValueError("Uploaded evidence paths must use opaque hosted references.")

        return self


def prepare_run_upload(
    run: RunRecord,
    events: Sequence[EventSchemaV1],
) -> RunUploadRequest:
    """Redact a local run and remove machine-specific evidence paths before upload.

    This prepares a metadata-only payload. Binary evidence transfer is deliberately not part of
    this contract; artifact upload will require a separate manifest and authorization flow.
    """
    sanitized_events: list[EventSchemaV1] = []
    for event in events:
        sanitized_event = redact_event(event, sanitize_paths=True)
        safe_evidence = [
            evidence.model_copy(update={"path": opaque_evidence_path(evidence.evidence_id)})
            for evidence in sanitized_event.evidence
        ]
        sanitized_events.append(sanitized_event.model_copy(update={"evidence": safe_evidence}))

    return RunUploadRequest(run=redact_run(run), events=tuple(sanitized_events))
