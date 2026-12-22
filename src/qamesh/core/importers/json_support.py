"""Shared identity, status, and event construction for JSON result importers."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast

from qamesh.core.events import EventSchemaV1, EventStatus, ExecutionError
from qamesh.core.importers.base import (
    ImportContext,
    event_id_for,
    event_times,
    redacted_error_text,
)


def timestamp_from_milliseconds(value: object) -> datetime | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or value < 0:
        return None
    try:
        return datetime.fromtimestamp(float(value) / 1000.0, tz=UTC)
    except (OverflowError, OSError, ValueError):
        return None


def string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [
        item.strip() for item in cast(list[Any], value) if isinstance(item, str) and item.strip()
    ]


def make_json_event(
    *,
    context: ImportContext,
    format_name: str,
    suite_name: str,
    classname: str,
    name: str,
    attempt: int,
    status: EventStatus,
    source_id: str | None = None,
    started_at: datetime | None = None,
    duration_ms: float = 0.0,
    tags: list[str] | None = None,
    metadata: dict[str, Any] | None = None,
    error_type: str | None = None,
    error_message: str | None = None,
    stack_trace: str | None = None,
) -> EventSchemaV1:
    test_case = f"{classname}::{name}" if classname else name
    engine_name = context.engine_name or format_name
    start, end, duration = event_times(started_at=started_at, duration_ms=duration_ms)
    full_metadata = {
        "imported_from": format_name,
        "nodeid": test_case,
        "attempt": attempt,
        **(metadata or {}),
    }
    error = None
    if status in {EventStatus.FAILED, EventStatus.ERROR}:
        error = ExecutionError(
            error_type=(error_type or f"{format_name.title()}Failure")[:200],
            message=redacted_error_text(error_message or "Imported test failed."),
            stack_trace=redacted_error_text(stack_trace) if stack_trace else None,
        )
    normalized_tags = sorted({tag.strip() for tag in (tags or []) if tag.strip()})
    return EventSchemaV1(
        event_id=event_id_for(
            run_id=context.run_id,
            format_name=format_name,
            suite_name=suite_name,
            classname=classname,
            name=name,
            attempt_index=attempt,
        ),
        run_id=context.run_id,
        trace_id=context.trace_id,
        engine_name=engine_name,
        layer=context.layer,
        suite_name=suite_name,
        test_case=test_case,
        test_id=f"{format_name}:{source_id}"
        if source_id
        else f"{engine_name}::{suite_name}::{test_case}",
        retry_attempt=attempt,
        status=status,
        started_at=start,
        ended_at=end,
        duration_ms=duration,
        environment=context.environment,
        device_info=context.device_info,
        tags=normalized_tags,
        metadata=full_metadata,
        error=error,
    )
