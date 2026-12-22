"""Shared importer protocol, context, and safe XML helpers."""

from __future__ import annotations

import hashlib
import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from qamesh.core.config import redact_text
from qamesh.core.events import (
    EventSchemaV1,
    EventStatus,
    LayerType,
    RunRecord,
    RunStatus,
)


class ImportErrorBase(ValueError):
    """Raised when an input report is malformed, unsafe, or unsupported."""


@dataclass(slots=True)
class ImportContext:
    run_id: str
    trace_id: str
    project_name: str
    environment: str
    suite_name: str
    engine_name: str | None = None
    layer: LayerType = LayerType.CORE
    device_info: dict[str, Any] = field(default_factory=dict[str, Any])
    max_file_size: int = 50 * 1024 * 1024
    attempt_offsets: dict[tuple[str, str, str], int] = field(
        default_factory=dict[tuple[str, str, str], int]
    )


@dataclass(frozen=True, slots=True)
class ImportResult:
    run: RunRecord
    events: list[EventSchemaV1]


class ImporterProtocol(Protocol):
    format_name: str

    def parse(self, path: Path, context: ImportContext) -> ImportResult: ...


def read_safe_json(path: Path, *, max_file_size: int) -> object:
    """Read one bounded JSON document without executing or following directory inputs."""
    try:
        if not path.is_file():
            raise ImportErrorBase(f"JSON input must be a regular file: {path}")
        size = path.stat().st_size
    except OSError as exc:
        raise ImportErrorBase(f"Cannot inspect JSON input {path}: {exc}") from exc
    if size <= 0:
        raise ImportErrorBase(f"JSON input is empty: {path}")
    if size > max_file_size:
        raise ImportErrorBase(
            f"JSON input exceeds the {max_file_size}-byte limit: {path} ({size} bytes)"
        )
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ImportErrorBase(f"Malformed JSON input {path}: {exc}") from exc


def read_safe_xml(path: Path, *, max_file_size: int) -> ET.Element:
    """Read bounded XML and reject DTD/entity declarations before stdlib parsing."""
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise ImportErrorBase(f"Cannot inspect XML input {path}: {exc}") from exc
    if size <= 0:
        raise ImportErrorBase(f"XML input is empty: {path}")
    if size > max_file_size:
        raise ImportErrorBase(
            f"XML input exceeds the {max_file_size}-byte limit: {path} ({size} bytes)"
        )
    try:
        payload = path.read_bytes()
    except OSError as exc:
        raise ImportErrorBase(f"Cannot read XML input {path}: {exc}") from exc
    declarations = re.compile(rb"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
    if declarations.search(payload):
        raise ImportErrorBase(f"XML DTD/entity declarations are not allowed: {path}")
    try:
        return ET.fromstring(payload)
    except ET.ParseError as exc:
        raise ImportErrorBase(f"Malformed XML input {path}: {exc}") from exc


def local_name(element: ET.Element) -> str:
    return element.tag.rsplit("}", 1)[-1].lower()


def child_text(parent: ET.Element, name: str) -> str:
    wanted = name.lower()
    for item in parent.iter():
        if item is not parent and local_name(item) == wanted:
            return (item.text or "").strip()
    return ""


def parse_timestamp(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        value = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise ImportErrorBase(f"Invalid report timestamp: {raw}") from exc
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def event_id_for(
    *,
    run_id: str,
    format_name: str,
    suite_name: str,
    classname: str,
    name: str,
    attempt_index: int,
) -> str:
    identity = "\0".join((run_id, format_name, suite_name, classname, name, str(attempt_index)))
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:32]


def next_attempt(context: ImportContext, classname: str, name: str) -> int:
    key = (context.suite_name, classname, name)
    offset = context.attempt_offsets.get(key, 0)
    context.attempt_offsets[key] = offset + 1
    return offset + 1


def imported_run(context: ImportContext, events: list[EventSchemaV1]) -> RunRecord:
    started = min((event.started_at for event in events), default=datetime.now(UTC))
    ended = max((event.ended_at for event in events), default=started)
    errors = sum(event.status == EventStatus.ERROR for event in events)
    failures = sum(event.status == EventStatus.FAILED for event in events)
    skipped = sum(event.status == EventStatus.SKIPPED for event in events)
    status = RunStatus.ERROR if errors else (RunStatus.FAILED if failures else RunStatus.PASSED)
    return RunRecord(
        run_id=context.run_id,
        project_name=context.project_name,
        environment=context.environment,
        engines=sorted({event.engine_name for event in events}),
        status=status,
        trace_id=context.trace_id,
        started_at=started,
        ended_at=ended,
        duration_ms=round(max(0.0, (ended - started).total_seconds() * 1000.0), 3),
        total_events=len(events),
        passed_events=sum(event.status == EventStatus.PASSED for event in events),
        failed_events=failures,
        skipped_events=skipped,
        error_events=errors,
        metadata={"imported": True},
    )


def event_times(
    *, started_at: datetime | None, duration_ms: float | None
) -> tuple[datetime, datetime, float]:
    start = started_at or datetime.now(UTC)
    duration = max(0.0, duration_ms or 0.0)
    return start, start + timedelta(milliseconds=duration), round(duration, 3)


def parse_seconds(raw: str | None) -> float:
    if raw in (None, ""):
        return 0.0
    try:
        seconds = float(raw)
    except ValueError as exc:
        raise ImportErrorBase(f"Invalid test duration: {raw}") from exc
    if seconds < 0:
        raise ImportErrorBase(f"Test duration cannot be negative: {raw}")
    return seconds * 1000.0


def redacted_error_text(value: str) -> str:
    return redact_text(value)[:100_000]
