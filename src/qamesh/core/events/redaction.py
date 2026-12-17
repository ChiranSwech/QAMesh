"""Canonical event and run secret-redaction helpers preserving fingerprints."""

from __future__ import annotations

from typing import Any, cast

from qamesh.core.config.loader import redact_secrets, redact_text
from qamesh.core.events.schema_v1 import (
    EventSchemaV1,
    EvidenceRef,
    ExecutionError,
    RunRecord,
)


def _as_str_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return {str(k): v for k, v in cast(dict[object, Any], raw).items()}
    return {}


def redact_execution_error(error: ExecutionError) -> ExecutionError:
    """Return a copy of *error* with secrets masked in message, stack trace, and details."""
    sanitized_msg = redact_text(error.message)
    sanitized_trace = redact_text(error.stack_trace) if error.stack_trace is not None else None
    sanitized_details = redact_secrets(error.details)
    return ExecutionError(
        error_type=error.error_type,
        message=sanitized_msg,
        stack_trace=sanitized_trace,
        details=_as_str_dict(sanitized_details),
    )


def redact_evidence_ref(ref: EvidenceRef) -> EvidenceRef:
    """Return a copy of *ref* with secrets masked in description and metadata."""
    sanitized_desc = redact_text(ref.description) if ref.description is not None else None
    sanitized_meta = redact_secrets(ref.metadata)
    return EvidenceRef(
        evidence_id=ref.evidence_id,
        kind=ref.kind,
        path=ref.path,
        media_type=ref.media_type,
        sha256=ref.sha256,
        description=sanitized_desc,
        metadata=_as_str_dict(sanitized_meta),
    )


def redact_event(event: EventSchemaV1) -> EventSchemaV1:
    """Return an immutable copy of *event* with secrets masked and fingerprint preserved."""
    sanitized_device = redact_secrets(event.device_info)
    sanitized_meta = redact_secrets(event.metadata)
    return event.model_copy(
        update={
            "device_info": _as_str_dict(sanitized_device),
            "evidence": [redact_evidence_ref(ref) for ref in event.evidence],
            "error": redact_execution_error(event.error) if event.error is not None else None,
            "metadata": _as_str_dict(sanitized_meta),
        }
    )


def redact_run(run: RunRecord) -> RunRecord:
    """Return an immutable copy of *run* with secrets masked in metadata."""
    sanitized_meta = redact_secrets(run.metadata)
    return run.model_copy(
        update={
            "metadata": _as_str_dict(sanitized_meta),
        }
    )
