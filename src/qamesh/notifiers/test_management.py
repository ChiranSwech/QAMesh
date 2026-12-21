"""Shared test identity mapping and retry reduction for test-management notifiers."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

from qamesh.core.config import redact_text
from qamesh.core.events.schema_v1 import EventSchemaV1


def _metadata_text(event: EventSchemaV1, name: str) -> str | None:
    value = event.metadata.get(name)
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return None


def resolve_external_id(
    event: EventSchemaV1,
    *,
    direct_metadata_key: str,
    id_map: Mapping[str, Any],
) -> str | None:
    """Resolve an explicit external ID, then configured aliases from test metadata/name."""
    direct = _metadata_text(event, direct_metadata_key)
    if direct:
        return direct
    candidates = [
        _metadata_text(event, "test_id"),
        _metadata_text(event, "nodeid"),
        event.test_case,
    ]
    for candidate in candidates:
        if candidate is None:
            continue
        value = id_map.get(candidate)
        if value is not None and str(value).strip():
            return str(value).strip()
    return None


def mapped_final_attempts(
    events: Sequence[EventSchemaV1],
    *,
    direct_metadata_key: str,
    id_map: Mapping[str, Any],
    strict_mapping: bool,
) -> list[tuple[str, EventSchemaV1, int]]:
    """Map events and select one final result per remote test case, retaining retry count."""
    grouped: dict[str, list[EventSchemaV1]] = defaultdict(list)
    missing: list[str] = []
    for event in events:
        external_id = resolve_external_id(
            event,
            direct_metadata_key=direct_metadata_key,
            id_map=id_map,
        )
        if external_id is None:
            missing.append(event.test_case)
        else:
            grouped[external_id].append(event)

    if strict_mapping and missing:
        examples = ", ".join(sorted(set(missing))[:5])
        raise ValueError(
            f"{len(missing)} QAMesh event(s) lack test-management IDs; "
            f"map test_id/nodeid/test_case or set strict_mapping=false. Examples: {examples}"
        )
    if not grouped:
        raise ValueError("No QAMesh events mapped to test-management test IDs")

    selected: list[tuple[str, EventSchemaV1, int]] = []
    for external_id, attempts in grouped.items():
        ordered = sorted(
            attempts,
            key=lambda event: (
                int(event.metadata.get("attempt", 0))
                if str(event.metadata.get("attempt", "0")).isdigit()
                else 0,
                event.ended_at,
                event.event_id,
            ),
        )
        selected.append((external_id, ordered[-1], len(ordered)))
    return sorted(selected, key=lambda row: row[0])


def result_comment(event: EventSchemaV1, retry_count: int) -> str:
    """Create a concise redacted comment that links a remote result to QAMesh evidence."""
    details = [
        f"QAMesh run: {event.run_id}",
        f"Trace ID: {event.trace_id}",
        f"Test: {event.test_case}",
    ]
    if retry_count > 1:
        details.append(f"Final of {retry_count} attempts")
    if event.error is not None:
        details.append(f"{event.error.error_type}: {event.error.message}")
    return redact_text("\n".join(details))[:4000]


def check_mappings(
    events: Sequence[EventSchemaV1],
    *,
    direct_metadata_key: str,
    id_map: Mapping[str, Any],
    require_integer_ids: bool = False,
) -> dict[str, Any]:
    """Validate event-to-external-ID mappings locally with zero remote API calls.

    Reports unmapped tests, multiple distinct test cases mapped to the same remote ID,
    and invalid non-integer IDs (e.g. for TestRail case IDs).
    """
    unmapped: set[str] = set()
    invalid_ids: dict[str, str] = {}
    id_to_tests: dict[str, set[str]] = defaultdict(set)
    mapped_events = 0

    for event in events:
        external_id = resolve_external_id(
            event,
            direct_metadata_key=direct_metadata_key,
            id_map=id_map,
        )
        if external_id is None:
            unmapped.add(event.test_case)
            continue
        mapped_events += 1
        id_to_tests[external_id].add(f"{event.suite_name}::{event.test_case}")
        if require_integer_ids:
            try:
                if int(external_id) < 1:
                    invalid_ids[event.test_case] = external_id
            except ValueError:
                invalid_ids[event.test_case] = external_id

    collisions = {
        ext_id: sorted(tests) for ext_id, tests in sorted(id_to_tests.items()) if len(tests) > 1
    }
    return {
        "total_events": len(events),
        "mapped_events": mapped_events,
        "unmapped_tests": sorted(unmapped),
        "duplicate_external_ids": collisions,
        "invalid_integer_ids": dict(sorted(invalid_ids.items())),
        "ready": not unmapped and not collisions and not invalid_ids and mapped_events > 0,
    }
