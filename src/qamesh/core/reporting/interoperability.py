"""Dependency-free JUnit XML and SARIF exporters for normalized QAMesh events."""

from __future__ import annotations

import hashlib
import json
import xml.etree.ElementTree as ET
from collections import defaultdict
from collections.abc import Sequence
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any, Literal
from urllib.parse import quote

from qamesh.core.config.loader import redact_text
from qamesh.core.events.redaction import redact_event, redact_path
from qamesh.core.events.schema_v1 import EventSchemaV1, EventStatus, RunRecord

JUnitWarnMapping = Literal["failure", "skipped"]


def _duration_seconds(duration_ms: float | None) -> str:
    return f"{max(0.0, duration_ms or 0.0) / 1000.0:.3f}"


def _case_identity(event: EventSchemaV1) -> tuple[str, str]:
    prefix, separator, name = event.test_case.rpartition("::")
    return (prefix, name) if separator and prefix and name else (event.suite_name, event.test_case)


def _junit_counts(
    events: Sequence[EventSchemaV1], warn_as: JUnitWarnMapping | None
) -> tuple[int, int, int]:
    warnings = sum(event.status == EventStatus.WARN for event in events)
    if warnings and warn_as is None:
        raise ValueError(
            "JUnit has no warning status; pass --junit-warn-as failure or skipped to choose "
            "an explicit mapping."
        )
    failures = sum(event.status == EventStatus.FAILED for event in events)
    errors = sum(event.status == EventStatus.ERROR for event in events)
    skipped = sum(event.status == EventStatus.SKIPPED for event in events)
    if warn_as == "failure":
        failures += warnings
    elif warn_as == "skipped":
        skipped += warnings
    return failures, errors, skipped


def format_junit_xml(
    run: RunRecord,
    events: Sequence[EventSchemaV1],
    *,
    warn_as: JUnitWarnMapping | None = None,
) -> str:
    """Render one run as JUnit XML, requiring an explicit mapping for QAMesh warnings."""
    failures, errors, skipped = _junit_counts(events, warn_as)
    duration_ms = (
        run.duration_ms
        if run.duration_ms is not None
        else sum(event.duration_ms or 0.0 for event in events)
    )
    suites: dict[tuple[str, str], list[EventSchemaV1]] = defaultdict(list)
    for event in events:
        suites[(event.suite_name, event.engine_name)].append(redact_event(event))

    root = ET.Element(
        "testsuites",
        {
            "name": redact_text(run.project_name),
            "tests": str(len(events)),
            "failures": str(failures),
            "errors": str(errors),
            "skipped": str(skipped),
            "time": _duration_seconds(duration_ms),
        },
    )
    for (suite_name, engine_name), suite_events in suites.items():
        suite_failures, suite_errors, suite_skipped = _junit_counts(suite_events, warn_as)
        suite = ET.SubElement(
            root,
            "testsuite",
            {
                "name": redact_text(f"{suite_name}.{engine_name}"),
                "tests": str(len(suite_events)),
                "failures": str(suite_failures),
                "errors": str(suite_errors),
                "skipped": str(suite_skipped),
                "time": _duration_seconds(sum(event.duration_ms or 0.0 for event in suite_events)),
                "timestamp": run.started_at.isoformat(),
            },
        )
        properties = ET.SubElement(suite, "properties")
        for name, value in (
            ("qamesh.run_id", run.run_id),
            ("qamesh.trace_id", run.trace_id),
            ("qamesh.environment", run.environment),
            ("qamesh.status", run.status.value),
        ):
            ET.SubElement(
                properties,
                "property",
                {"name": name, "value": redact_text(value)},
            )
        for event in suite_events:
            classname, case_name = _case_identity(event)
            case = ET.SubElement(
                suite,
                "testcase",
                {
                    "classname": redact_text(classname),
                    "name": redact_text(case_name),
                    "time": _duration_seconds(event.duration_ms),
                },
            )
            if event.status in {EventStatus.FAILED, EventStatus.ERROR}:
                err = event.error
                child_name = "error" if event.status == EventStatus.ERROR else "failure"
                node = ET.SubElement(
                    case,
                    child_name,
                    {
                        "type": redact_text(err.error_type) if err else "QAMeshFailure",
                        "message": redact_text(err.message) if err else "Test failed.",
                    },
                )
                if err is not None:
                    node.text = redact_text(err.stack_trace or err.message)
            elif event.status == EventStatus.SKIPPED:
                reason = event.metadata.get("skip_reason")
                ET.SubElement(
                    case,
                    "skipped",
                    {"message": redact_text(str(reason)) if reason else "Test skipped."},
                )
            elif event.status == EventStatus.WARN:
                warning = event.error.message if event.error else "Non-blocking QAMesh warning."
                if warn_as == "failure":
                    node = ET.SubElement(
                        case,
                        "failure",
                        {"type": "QAMeshWarning", "message": redact_text(warning)},
                    )
                    node.text = "QAMesh warning explicitly mapped to JUnit failure."
                else:
                    ET.SubElement(
                        case,
                        "skipped",
                        {
                            "type": "QAMeshWarning",
                            "message": redact_text(
                                "Executed with a QAMesh warning; mapped to JUnit skipped. "
                                + warning
                            ),
                        },
                    )

    xml = ET.tostring(root, encoding="unicode", short_empty_elements=True)
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + xml


def _source_location(event: EventSchemaV1) -> dict[str, Any] | None:
    raw_path = event.metadata.get("file_path", event.metadata.get("file"))
    if not isinstance(raw_path, str) or not raw_path.strip():
        return None
    normalized = raw_path.strip().replace("\\", "/")
    posix_path = PurePosixPath(normalized)
    windows_path = PureWindowsPath(raw_path.strip())
    if (
        posix_path.is_absolute()
        or windows_path.is_absolute()
        or windows_path.drive
        or not posix_path.parts
        or any(part in {"", ".", ".."} for part in posix_path.parts)
    ):
        return None

    start_line = event.metadata.get("start_line", event.metadata.get("line"))
    end_line = event.metadata.get("end_line", start_line)
    region: dict[str, int] | None = None
    if (
        isinstance(start_line, int)
        and not isinstance(start_line, bool)
        and start_line > 0
        and isinstance(end_line, int)
        and not isinstance(end_line, bool)
        and end_line >= start_line
    ):
        region = {"startLine": start_line, "endLine": end_line}

    safe_path = redact_path(posix_path.as_posix())
    physical: dict[str, Any] = {"artifactLocation": {"uri": quote(safe_path, safe="/.-_~")}}
    if region is not None:
        physical["region"] = region
    return {"physicalLocation": physical}


def _sarif_rule(status: EventStatus) -> tuple[str, str, str]:
    if status == EventStatus.WARN:
        return "QAMesh.Warning", "warning", "Non-blocking quality warning"
    if status == EventStatus.ERROR:
        return "QAMesh.ExecutionError", "error", "Test execution error"
    return "QAMesh.TestFailure", "error", "Test failure"


def _finding_fingerprint(event: EventSchemaV1, message: str) -> str:
    if event.error_fingerprint:
        return hashlib.sha256(event.error_fingerprint.encode("utf-8")).hexdigest()
    identity = "|".join(
        (event.engine_name, event.suite_name, event.test_case, event.status.value, message)
    )
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def format_sarif(run: RunRecord, events: Sequence[EventSchemaV1]) -> str:
    """Render failed, errored, and warning events as SARIF 2.1.0 results."""
    rule_data = {
        "QAMesh.TestFailure": {
            "id": "QAMesh.TestFailure",
            "name": "QAMeshTestFailure",
            "shortDescription": {"text": "A QAMesh test or quality check failed."},
            "defaultConfiguration": {"level": "error"},
        },
        "QAMesh.ExecutionError": {
            "id": "QAMesh.ExecutionError",
            "name": "QAMeshExecutionError",
            "shortDescription": {"text": "A QAMesh test or quality check errored."},
            "defaultConfiguration": {"level": "error"},
        },
        "QAMesh.Warning": {
            "id": "QAMesh.Warning",
            "name": "QAMeshWarning",
            "shortDescription": {"text": "A QAMesh check completed with a warning."},
            "defaultConfiguration": {"level": "warning"},
        },
    }
    rules = list(rule_data)
    results: list[dict[str, Any]] = []
    for raw_event in events:
        if raw_event.status in {EventStatus.PASSED, EventStatus.SKIPPED}:
            continue
        event = redact_event(raw_event)
        rule_id, level, fallback = _sarif_rule(event.status)
        message = event.error.message if event.error else fallback
        location = _source_location(event)
        if location is None:
            location = {
                "logicalLocations": [
                    {
                        "name": redact_text(event.test_case),
                        "fullyQualifiedName": redact_text(f"{event.suite_name}::{event.test_case}"),
                        "kind": "test",
                    }
                ]
            }
        result: dict[str, Any] = {
            "ruleId": rule_id,
            "ruleIndex": rules.index(rule_id),
            "level": level,
            "message": {"text": redact_text(message)},
            "partialFingerprints": {
                "qameshFindingFingerprint/v1": _finding_fingerprint(event, message)
            },
            "locations": [location],
            "properties": {
                "runId": redact_text(run.run_id),
                "traceId": redact_text(event.trace_id),
                "eventId": redact_text(event.event_id),
                "engine": redact_text(event.engine_name),
                "layer": event.layer.value,
                "suite": redact_text(event.suite_name),
                "testCase": redact_text(event.test_case),
                "status": event.status.value,
            },
        }
        results.append(result)

    payload = {
        "$schema": (
            "https://docs.oasis-open.org/sarif/sarif/v2.1.0/os/schemas/sarif-schema-2.1.0.json"
        ),
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "QAMesh",
                        "informationUri": "https://github.com/ChiranSwech/QAMesh",
                        "rules": list(rule_data.values()),
                    }
                },
                "automationDetails": {"id": f"{redact_text(run.project_name)}:{run.run_id}"},
                "properties": {
                    "qameshRunId": redact_text(run.run_id),
                    "qameshTraceId": redact_text(run.trace_id),
                    "qameshStatus": run.status.value,
                    "environment": redact_text(run.environment),
                },
                "results": results,
            }
        ],
    }
    return json.dumps(payload, indent=2, ensure_ascii=False)
