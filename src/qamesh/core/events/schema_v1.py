"""Version 1 of the canonical QAMesh execution event and evidence schema."""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

EVENT_SCHEMA_VERSION: Literal["1.0.0"] = "1.0.0"


def new_trace_id() -> str:
    """Return a W3C-compatible 32-character lowercase hexadecimal trace ID."""
    return uuid.uuid4().hex


def new_span_id() -> str:
    """Return a W3C-compatible 16-character lowercase hexadecimal span ID."""
    return uuid.uuid4().hex[:16]


def compute_error_fingerprint(
    engine_name: str,
    test_case: str,
    error_type: str,
    message: str,
) -> str:
    """Compute a deterministic short fingerprint for failure clustering and deduplication."""
    normalized = "|".join(
        part.strip().lower() for part in (engine_name, test_case, error_type, message)
    )
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


class StrictSchemaModel(BaseModel):
    """Base model enforcing strict validation across all QAMesh schemas."""

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)


class LayerType(StrEnum):
    """Supported testing categories within QAMesh."""

    CORE = "core"
    WEB = "web"
    MOBILE = "mobile"
    API = "api"
    ACCESSIBILITY = "accessibility"
    PERFORMANCE = "performance"
    AI_EVAL = "ai_eval"
    EXPLORATORY = "exploratory"


class EventStatus(StrEnum):
    """Normalized execution outcome for an individual test or check event."""

    PASSED = "passed"
    FAILED = "failed"
    SKIPPED = "skipped"
    ERROR = "error"
    WARN = "warn"


class RunStatus(StrEnum):
    """Aggregated lifecycle outcome for a complete QAMesh run."""

    RUNNING = "running"
    PASSED = "passed"
    FAILED = "failed"
    ERROR = "error"
    INTERRUPTED = "interrupted"


class EvidenceKind(StrEnum):
    """Classification of artifacts produced during execution."""

    SCREENSHOT = "screenshot"
    TRACE = "trace"
    LOG = "log"
    NETWORK = "network"
    ACCESSIBILITY_TREE = "accessibility_tree"
    REPORT = "report"
    ARTIFACT = "artifact"


class EvidenceRef(StrictSchemaModel):
    """Reference to an execution artifact stored outside the event row."""

    evidence_id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    kind: EvidenceKind
    path: str = Field(min_length=1)
    media_type: str = "application/octet-stream"
    sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    description: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict[str, Any])

    @property
    def display_path(self) -> str:
        """Return the secret-redacted external display path for logs, reports, and APIs."""
        from qamesh.core.events.redaction import redact_path

        return redact_path(self.path)


class ExecutionError(StrictSchemaModel):
    """Structured error information attached to failed or errored events."""

    error_type: str = Field(min_length=1)
    message: str = Field(min_length=1)
    stack_trace: str | None = None
    details: dict[str, Any] = Field(default_factory=dict[str, Any])


class EventSchemaV1(StrictSchemaModel):
    """Canonical versioned execution event produced by every QAMesh engine adapter."""

    schema_version: Literal["1.0.0"] = EVENT_SCHEMA_VERSION
    event_id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    run_id: str = Field(min_length=1)
    trace_id: str = Field(default_factory=new_trace_id, pattern=r"^[0-9a-f]{32}$")
    span_id: str = Field(default_factory=new_span_id, pattern=r"^[0-9a-f]{16}$")
    parent_span_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{16}$")

    engine_name: str = Field(min_length=1)
    layer: LayerType
    suite_name: str = Field(min_length=1)
    test_case: str = Field(min_length=1)
    status: EventStatus

    started_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    ended_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    duration_ms: float | None = Field(default=None, ge=0.0)

    environment: str = Field(default="local", min_length=1)
    device_info: dict[str, Any] = Field(default_factory=dict[str, Any])
    metrics: dict[str, float] = Field(default_factory=dict[str, float])
    evidence: list[EvidenceRef] = Field(default_factory=list[EvidenceRef])
    error: ExecutionError | None = None
    error_fingerprint: str | None = None
    tags: list[str] = Field(default_factory=list[str])
    metadata: dict[str, Any] = Field(default_factory=dict[str, Any])

    @model_validator(mode="after")
    def _normalize_duration_and_fingerprint(self) -> EventSchemaV1:
        if self.ended_at < self.started_at:
            raise ValueError("ended_at must be greater than or equal to started_at")

        if self.duration_ms is None:
            delta_ms = (self.ended_at - self.started_at).total_seconds() * 1000.0
            object.__setattr__(self, "duration_ms", round(max(0.0, delta_ms), 3))

        if self.error is not None and self.error_fingerprint is None:
            object.__setattr__(
                self,
                "error_fingerprint",
                compute_error_fingerprint(
                    engine_name=self.engine_name,
                    test_case=self.test_case,
                    error_type=self.error.error_type,
                    message=self.error.message,
                ),
            )

        return self


class RunRecord(StrictSchemaModel):
    """Top-level persisted execution run summary."""

    schema_version: Literal["1.0.0"] = EVENT_SCHEMA_VERSION
    run_id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    project_name: str = Field(min_length=1)
    environment: str = Field(default="local", min_length=1)
    engines: list[str] = Field(default_factory=list[str])
    status: RunStatus = RunStatus.RUNNING
    trace_id: str = Field(default_factory=new_trace_id, pattern=r"^[0-9a-f]{32}$")
    started_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    ended_at: datetime | None = None
    duration_ms: float | None = Field(default=None, ge=0.0)
    total_events: int = Field(default=0, ge=0)
    passed_events: int = Field(default=0, ge=0)
    failed_events: int = Field(default=0, ge=0)
    skipped_events: int = Field(default=0, ge=0)
    error_events: int = Field(default=0, ge=0)
    metadata: dict[str, Any] = Field(default_factory=dict[str, Any])
