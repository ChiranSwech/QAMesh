"""Safe stdlib JUnit XML importer."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from pathlib import Path

from qamesh.core.events import EventSchemaV1, EventStatus, ExecutionError
from qamesh.core.importers.base import (
    ImportContext,
    ImportErrorBase,
    ImportResult,
    event_id_for,
    event_times,
    imported_run,
    local_name,
    next_attempt,
    parse_seconds,
    parse_timestamp,
    read_safe_xml,
    redacted_error_text,
)

_EXPECTED_RE = re.compile(r"\b(?:xpass|xfail|expected[ -]failure|expected failure)\b", re.I)


def _testcases(root: ET.Element) -> Iterator[tuple[ET.Element, str]]:
    def walk(node: ET.Element, suite_name: str) -> Iterator[tuple[ET.Element, str]]:
        current_suite = node.attrib.get("name", suite_name)
        for child in list(node):
            kind = local_name(child)
            if kind == "testcase":
                yield child, current_suite
            elif kind in {"testsuite", "testsuites"}:
                yield from walk(child, current_suite)

    yield from walk(root, "")


def _case_metadata(case: ET.Element) -> dict[str, str]:
    """Preserve explicitly recognized test-management IDs from JUnit properties."""
    allowed = {
        "test_id",
        "xray_test_key",
        "testrail_case_id",
        "requirement_id",
        "requirement_ids",
    }
    metadata: dict[str, str] = {}
    for properties in list(case):
        if local_name(properties) != "properties":
            continue
        for prop in list(properties):
            if local_name(prop) != "property":
                continue
            name = prop.attrib.get("name", "").strip().lower().replace("qamesh.", "")
            value = prop.attrib.get("value", prop.text or "").strip()
            if name in allowed and value:
                metadata[name] = redacted_error_text(value)[:1000]
    return metadata


class JUnitImporter:
    format_name = "junit"

    def parse(self, path: Path, context: ImportContext) -> ImportResult:
        root = read_safe_xml(path, max_file_size=context.max_file_size)
        if local_name(root) not in {"testsuite", "testsuites"}:
            raise ImportErrorBase(f"JUnit root must be <testsuite> or <testsuites>: {path}")
        events: list[EventSchemaV1] = []
        for case, suite_name in _testcases(root):
            name = case.attrib.get("name", "").strip()
            if not name:
                raise ImportErrorBase(f"JUnit testcase is missing its name in {path}")
            classname = case.attrib.get("classname", suite_name or context.suite_name).strip()
            if not classname:
                classname = context.suite_name
            test_case = f"{classname}::{name}"
            outcome_nodes = [
                node for node in list(case) if local_name(node) in {"failure", "error", "skipped"}
            ]
            if len(outcome_nodes) > 1:
                raise ImportErrorBase(f"JUnit testcase has conflicting outcomes: {test_case}")
            outcome = outcome_nodes[0] if outcome_nodes else None
            body = (outcome.text or "").strip() if outcome is not None else ""
            message = outcome.attrib.get("message", "").strip() if outcome is not None else ""
            error_type = outcome.attrib.get("type", "").strip() if outcome is not None else ""
            combined = " ".join((error_type, message, body))
            expected = bool(_EXPECTED_RE.search(combined))
            qamesh_warning = (
                outcome is not None
                and local_name(outcome) == "skipped"
                and error_type.casefold() == "qameshwarning"
            )

            attempt = next_attempt(context, classname, name)
            metadata: dict[str, object] = {
                "imported_from": "junit",
                "nodeid": test_case,
                "attempt": attempt,
            }
            metadata.update(_case_metadata(case))
            if outcome is None:
                status = EventStatus.PASSED
            elif qamesh_warning:
                status = EventStatus.WARN
                metadata["exported_status"] = "warn"
                if message or body:
                    metadata["warning_reason"] = redacted_error_text(message or body)
            elif local_name(outcome) == "skipped":
                if expected:
                    status = EventStatus.WARN
                    metadata["expected_failure"] = True
                else:
                    status = EventStatus.SKIPPED
                    if message or body:
                        metadata["skip_reason"] = redacted_error_text(message or body)
            elif expected:
                status = EventStatus.WARN
                metadata["expected_failure"] = True
            else:
                status = EventStatus.ERROR if local_name(outcome) == "error" else EventStatus.FAILED

            timestamp = parse_timestamp(case.attrib.get("timestamp")) or parse_timestamp(
                root.attrib.get("timestamp")
            )
            duration_ms = parse_seconds(case.attrib.get("time"))
            start, end, duration = event_times(started_at=timestamp, duration_ms=duration_ms)
            trace_name = context.suite_name
            event_id = event_id_for(
                run_id=context.run_id,
                format_name=(
                    f"{self.format_name}:{context.engine_name}"
                    if context.engine_name
                    else self.format_name
                ),
                suite_name=trace_name,
                classname=classname,
                name=name,
                attempt_index=attempt,
            )
            error = None
            if status in {EventStatus.FAILED, EventStatus.ERROR}:
                safe_message = redacted_error_text(message or body or "Test reported a failure.")
                error = ExecutionError(
                    error_type=error_type
                    or ("JUnitError" if status == EventStatus.ERROR else "JUnitFailure"),
                    message=safe_message,
                    stack_trace=redacted_error_text(body) if body else None,
                )
            events.append(
                EventSchemaV1(
                    event_id=event_id,
                    run_id=context.run_id,
                    trace_id=context.trace_id,
                    engine_name=context.engine_name or "junit",
                    layer=context.layer,
                    suite_name=context.suite_name,
                    test_case=test_case,
                    test_id="::".join(
                        (context.engine_name or "junit", context.suite_name, classname, name)
                    ),
                    retry_attempt=attempt,
                    status=status,
                    started_at=start,
                    ended_at=end,
                    duration_ms=duration,
                    environment=context.environment,
                    device_info=context.device_info,
                    error=error,
                    tags=[context.engine_name] if context.engine_name else [],
                    metadata=metadata,
                )
            )
        if not events:
            raise ImportErrorBase(f"JUnit report contains no <testcase> elements: {path}")
        return ImportResult(run=imported_run(context, events), events=events)
