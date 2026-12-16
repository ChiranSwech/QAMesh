"""Unit tests for EventSchemaV1 and RunRecord models."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from qamesh.core.events import (
    EVENT_SCHEMA_VERSION,
    EventSchemaV1,
    EventStatus,
    EvidenceKind,
    EvidenceRef,
    ExecutionError,
    LayerType,
    RunRecord,
    compute_error_fingerprint,
)


def test_event_schema_defaults_and_duration() -> None:
    started = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
    ended = started + timedelta(milliseconds=125)

    event = EventSchemaV1(
        run_id="run_123",
        engine_name="dummy",
        layer=LayerType.CORE,
        suite_name="smoke",
        test_case="test_example",
        status=EventStatus.PASSED,
        started_at=started,
        ended_at=ended,
        evidence=[EvidenceRef(kind=EvidenceKind.LOG, path="artifacts/run.json")],
    )

    assert event.schema_version == EVENT_SCHEMA_VERSION
    assert len(event.trace_id) == 32
    assert len(event.span_id) == 16
    assert event.duration_ms == 125.0
    assert event.error_fingerprint is None


def test_event_schema_rejects_invalid_timestamps_and_extra_fields() -> None:
    now = datetime.now(UTC)
    with pytest.raises(ValidationError):
        EventSchemaV1(
            run_id="run_123",
            engine_name="dummy",
            layer=LayerType.CORE,
            suite_name="smoke",
            test_case="test_bad_time",
            status=EventStatus.PASSED,
            started_at=now,
            ended_at=now - timedelta(seconds=1),
        )

    with pytest.raises(ValidationError):
        EventSchemaV1.model_validate(
            {
                "run_id": "run_123",
                "engine_name": "dummy",
                "layer": "core",
                "suite_name": "smoke",
                "test_case": "test_extra",
                "status": "passed",
                "unexpected_field": True,
            }
        )


def test_event_schema_auto_computes_deterministic_error_fingerprint() -> None:
    err = ExecutionError(error_type="AssertionError", message="Expected 200, got 500")
    ev1 = EventSchemaV1(
        run_id="run_1",
        engine_name="api",
        layer=LayerType.API,
        suite_name="checkout",
        test_case="test_pay",
        status=EventStatus.FAILED,
        error=err,
    )
    ev2 = EventSchemaV1(
        run_id="run_2",
        engine_name="api",
        layer=LayerType.API,
        suite_name="checkout",
        test_case="test_pay",
        status=EventStatus.FAILED,
        error=err,
    )

    expected = compute_error_fingerprint(
        "api",
        "test_pay",
        "AssertionError",
        "Expected 200, got 500",
    )
    assert ev1.error_fingerprint == expected
    assert ev1.error_fingerprint == ev2.error_fingerprint


def test_run_record_defaults() -> None:
    run = RunRecord(project_name="payments", engines=["dummy"])
    assert run.schema_version == EVENT_SCHEMA_VERSION
    assert run.total_events == 0
    assert len(run.trace_id) == 32
