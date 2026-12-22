"""Safe stdlib .NET TRX importer."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

from qamesh.core.events import EventSchemaV1, EventStatus, ExecutionError, LayerType
from qamesh.core.importers.base import (
    ImportContext,
    ImportErrorBase,
    ImportResult,
    child_text,
    event_id_for,
    event_times,
    imported_run,
    local_name,
    next_attempt,
    parse_timestamp,
    read_safe_xml,
    redacted_error_text,
)

_DURATION_RE = re.compile(
    r"^P(?:\d+D)?(?:T(?:(?P<h>\d+(?:\.\d+)?)H)?(?:(?P<m>\d+(?:\.\d+)?)M)?"
    r"(?:(?P<s>\d+(?:\.\d+)?)S)?)?$"
)


def _duration_ms(raw: str | None) -> float:
    if not raw:
        return 0.0
    match = _DURATION_RE.fullmatch(raw.strip())
    if not match:
        raise ImportErrorBase(f"Invalid TRX duration: {raw}")
    seconds = sum(
        float(match.group(name) or 0.0) * scale
        for name, scale in (("h", 3600), ("m", 60), ("s", 1))
    )
    if "D" in raw:
        days = re.search(r"P(\d+)D", raw)
        seconds += int(days.group(1)) * 86400 if days else 0
    return seconds * 1000.0


def _children_by_name(root: ET.Element, name: str) -> list[ET.Element]:
    return [element for element in root.iter() if local_name(element) == name]


def _attribute(element: ET.Element, name: str) -> str:
    wanted = name.lower()
    return next((value for key, value in element.attrib.items() if key.lower() == wanted), "")


class TRXImporter:
    format_name = "trx"

    def parse(self, path: Path, context: ImportContext) -> ImportResult:
        root = read_safe_xml(path, max_file_size=context.max_file_size)
        if local_name(root) != "testrun":
            raise ImportErrorBase(f"TRX root must be <TestRun>: {path}")
        definitions: dict[str, tuple[str, str]] = {}
        for unit_test in _children_by_name(root, "unittest"):
            test_id = _attribute(unit_test, "id")
            name = _attribute(unit_test, "name").strip()
            method = next(
                (child for child in list(unit_test) if local_name(child) == "testmethod"), None
            )
            classname = _attribute(method, "classname") if method is not None else ""
            if test_id and name:
                definitions[test_id] = (classname, name)

        results = _children_by_name(root, "unittestresult")
        events: list[EventSchemaV1] = []
        for result in results:
            test_id = _attribute(result, "testid")
            class_from_def, name_from_def = definitions.get(test_id, ("", ""))
            name = _attribute(result, "testname").strip() or name_from_def
            if not name:
                raise ImportErrorBase("TRX UnitTestResult is missing testName")
            classname = class_from_def or _attribute(result, "classname").strip()
            classname = classname or context.suite_name
            outcome_raw = _attribute(result, "outcome").strip()
            outcome = outcome_raw.lower()
            duration_ms = _duration_ms(_attribute(result, "duration"))
            start_time = parse_timestamp(_attribute(result, "starttime"))
            end_time = parse_timestamp(_attribute(result, "endtime"))
            if start_time is None and end_time is not None:
                start_time = end_time
            if start_time is not None and end_time is not None:
                duration_ms = max(duration_ms, (end_time - start_time).total_seconds() * 1000.0)
            start, end, duration = event_times(started_at=start_time, duration_ms=duration_ms)
            details = "\n".join(
                part
                for part in (child_text(result, "message"), child_text(result, "stacktrace"))
                if part
            )
            if "xfail" in outcome or "xpass" in outcome or "expected" in outcome:
                status = EventStatus.WARN
            elif outcome in {"passed", "completed"}:
                status = EventStatus.PASSED
            elif outcome in {"failed"}:
                status = EventStatus.FAILED
            elif outcome in {"error", "timeout", "aborted", "notrunnable"}:
                status = EventStatus.ERROR
            elif outcome in {"notexecuted", "inconclusive", "disconnected", "warning"}:
                status = EventStatus.SKIPPED if outcome == "notexecuted" else EventStatus.WARN
            else:
                raise ImportErrorBase(f"Unsupported TRX outcome '{outcome_raw}' for {name}")

            attempt = next_attempt(context, classname, name)
            metadata: dict[str, object] = {
                "imported_from": "trx",
                "nodeid": f"{classname}::{name}",
                "attempt": attempt,
                "trx_outcome": outcome_raw,
            }
            if status == EventStatus.SKIPPED and details:
                metadata["skip_reason"] = redacted_error_text(details)
            if status == EventStatus.WARN and ("xfail" in outcome or "expected" in outcome):
                metadata["expected_failure"] = True
            event_id = event_id_for(
                run_id=context.run_id,
                format_name=self.format_name,
                suite_name=context.suite_name,
                classname=classname,
                name=name,
                attempt_index=attempt,
            )
            error = None
            if status in {EventStatus.FAILED, EventStatus.ERROR}:
                error = ExecutionError(
                    error_type=outcome_raw or "TRXFailure",
                    message=redacted_error_text(details or f"TRX outcome: {outcome_raw}"),
                    stack_trace=redacted_error_text(child_text(result, "stacktrace"))
                    if child_text(result, "stacktrace")
                    else None,
                )
            events.append(
                EventSchemaV1(
                    event_id=event_id,
                    run_id=context.run_id,
                    trace_id=context.trace_id,
                    engine_name="trx",
                    layer=LayerType.CORE,
                    suite_name=context.suite_name,
                    test_case=f"{classname}::{name}",
                    test_id=f"trx::{context.suite_name}::{classname}::{name}",
                    retry_attempt=attempt,
                    status=status,
                    started_at=start,
                    ended_at=end,
                    duration_ms=duration,
                    environment=context.environment,
                    error=error,
                    metadata=metadata,
                )
            )
        if not events:
            raise ImportErrorBase(f"TRX report contains no <UnitTestResult> elements: {path}")
        return ImportResult(run=imported_run(context, events), events=events)
