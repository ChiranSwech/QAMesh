"""Tests for dependency-free JUnit and SARIF export formats."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path

import pytest

from qamesh.core.events import (
    EventSchemaV1,
    EventStatus,
    ExecutionError,
    LayerType,
    RunRecord,
    RunStatus,
)
from qamesh.core.importers.base import ImportContext
from qamesh.core.importers.junit import JUnitImporter
from qamesh.core.reporting.interoperability import format_junit_xml, format_sarif


def _run() -> RunRecord:
    return RunRecord(
        run_id="interop-run",
        project_name="checkout",
        environment="ci",
        engines=["pytest"],
        status=RunStatus.FAILED,
        trace_id="a" * 32,
        started_at=datetime(2026, 3, 1, tzinfo=UTC),
        ended_at=datetime(2026, 3, 1, 0, 0, 1, tzinfo=UTC),
        duration_ms=1000,
        total_events=5,
        passed_events=1,
        failed_events=1,
        skipped_events=1,
        error_events=1,
    )


def _event(
    name: str,
    status: EventStatus,
    *,
    metadata: dict[str, object] | None = None,
    error: ExecutionError | None = None,
) -> EventSchemaV1:
    return EventSchemaV1(
        run_id="interop-run",
        trace_id="a" * 32,
        engine_name="pytest",
        layer=LayerType.CORE,
        suite_name="unit",
        test_case=f"tests/test_checkout.py::{name}",
        status=status,
        duration_ms=125,
        metadata=metadata or {},
        error=error,
    )


def test_junit_requires_explicit_warning_mapping_and_redacts_output() -> None:
    events = [
        _event("passed", EventStatus.PASSED),
        _event(
            "failed",
            EventStatus.FAILED,
            error=ExecutionError(
                error_type="AssertionError",
                message="api_token=top-secret",
                stack_trace="AssertionError: api_token=top-secret",
            ),
        ),
        _event(
            "warned",
            EventStatus.WARN,
            error=ExecutionError(
                error_type="ExpectedWarning",
                message="Non-blocking compatibility notice",
            ),
        ),
    ]

    with pytest.raises(ValueError, match="explicit mapping"):
        format_junit_xml(_run(), events)

    rendered = format_junit_xml(_run(), events, warn_as="skipped")
    root = ET.fromstring(rendered)
    warning = root.find(".//testcase[@name='warned']/skipped")
    assert root.attrib["tests"] == "3"
    assert root.attrib["failures"] == "1"
    assert root.attrib["skipped"] == "1"
    assert warning is not None
    assert warning.attrib["type"] == "QAMeshWarning"
    assert "Executed with a QAMesh warning" in warning.attrib["message"]
    assert "top-secret" not in rendered


def test_qamesh_junit_warning_round_trips_as_warn(tmp_path: Path) -> None:
    warning_event = _event(
        "compatibility",
        EventStatus.WARN,
        error=ExecutionError(
            error_type="ExpectedWarning",
            message="Non-blocking compatibility notice",
        ),
    )
    path = tmp_path / "run.xml"
    path.write_text(format_junit_xml(_run(), [warning_event], warn_as="skipped"), encoding="utf-8")
    result = JUnitImporter().parse(
        path,
        ImportContext(
            run_id="round-trip-run",
            trace_id="b" * 32,
            project_name="checkout",
            environment="ci",
            suite_name="round-trip",
        ),
    )

    assert result.events[0].status == EventStatus.WARN
    assert result.events[0].metadata["warning_reason"] == (
        "Executed with a QAMesh warning; mapped to JUnit skipped. Non-blocking compatibility notice"
    )


def test_sarif_maps_statuses_and_uses_only_safe_source_locations() -> None:
    events = [
        _event("passed", EventStatus.PASSED),
        _event("skipped", EventStatus.SKIPPED),
        _event(
            "failed",
            EventStatus.FAILED,
            metadata={"file_path": "tests/test_checkout.py", "line": 12},
            error=ExecutionError(
                error_type="AssertionError",
                message="password=hunter2 was returned",
            ),
        ),
        _event(
            "warning",
            EventStatus.WARN,
            metadata={"file_path": "../outside.py", "line": 5},
        ),
    ]

    payload = json.loads(format_sarif(_run(), events))
    sarif_run = payload["runs"][0]
    results = sarif_run["results"]

    assert payload["version"] == "2.1.0"
    assert len(results) == 2
    failed = next(item for item in results if item["level"] == "error")
    warning = next(item for item in results if item["level"] == "warning")
    physical = failed["locations"][0]["physicalLocation"]
    assert physical["artifactLocation"]["uri"] == "tests/test_checkout.py"
    assert physical["region"]["startLine"] == 12
    assert "outside.py" not in json.dumps(warning)
    assert warning["locations"][0]["logicalLocations"][0]["kind"] == "test"
    assert "hunter2" not in json.dumps(payload)
    assert failed["partialFingerprints"]["qameshFindingFingerprint/v1"]
