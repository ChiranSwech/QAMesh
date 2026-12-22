"""Importer for Allure 2 result JSON files."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

from qamesh.core.events import EventSchemaV1, EventStatus
from qamesh.core.importers.base import (
    ImportContext,
    ImportErrorBase,
    ImportResult,
    imported_run,
    next_attempt,
    read_safe_json,
)
from qamesh.core.importers.json_support import make_json_event, timestamp_from_milliseconds


def _labels(payload: dict[str, Any]) -> tuple[str, list[str], dict[str, str]]:
    raw_labels = payload.get("labels", [])
    labels = cast(list[Any], raw_labels) if isinstance(raw_labels, list) else []
    by_name: dict[str, str] = {}
    tags: list[str] = []
    for label in labels:
        if not isinstance(label, dict):
            continue
        label = cast(dict[str, Any], label)
        name, value = label.get("name"), label.get("value")
        if not isinstance(name, str) or not isinstance(value, str) or not value.strip():
            continue
        normalized = name.strip().lower()
        value = value.strip()
        by_name.setdefault(normalized, value)
        if normalized in {"tag", "feature", "story", "epic", "severity"}:
            tags.append(f"{normalized}:{value}")
    suite = next(
        (by_name[key] for key in ("parentSuite", "suite", "subSuite") if by_name.get(key)),
        "allure",
    )
    dimensions = {
        "owner": by_name.get("owner", ""),
        "priority": by_name.get("severity", ""),
        "feature": by_name.get("feature", ""),
        "module": by_name.get("package", ""),
    }
    return suite, sorted(set(tags)), dimensions


class AllureImporter:
    """Import Allure result files, preserving labels, history IDs, and retry attempts."""

    format_name = "allure"

    def parse(self, path: Path, context: ImportContext) -> ImportResult:
        raw_payload = read_safe_json(path, max_file_size=context.max_file_size)
        if not isinstance(raw_payload, dict):
            raise ImportErrorBase("Allure result root must be an object")
        payload = cast(dict[str, Any], raw_payload)
        name = payload.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ImportErrorBase("Allure result is missing its test name")
        raw_status = str(payload.get("status", "unknown")).lower()
        status = {
            "passed": EventStatus.PASSED,
            "failed": EventStatus.FAILED,
            "broken": EventStatus.ERROR,
            "skipped": EventStatus.SKIPPED,
            "unknown": EventStatus.WARN,
        }.get(raw_status)
        if status is None:
            raise ImportErrorBase(f"Unsupported Allure status '{raw_status}'")
        suite, tags, dimensions = _labels(payload)
        classname = str(payload.get("fullName") or suite).strip()
        test_key = str(payload.get("historyId") or payload.get("fullName") or name).strip()
        attempt = next_attempt(context, classname, test_key)
        start_ms = payload.get("start")
        stop_ms = payload.get("stop")
        started = timestamp_from_milliseconds(start_ms)
        duration = 0.0
        if isinstance(start_ms, (int, float)) and isinstance(stop_ms, (int, float)):
            duration = max(0.0, float(stop_ms) - float(start_ms))
        details = payload.get("statusDetails", {})
        details = cast(dict[str, Any], details) if isinstance(details, dict) else {}
        message = str(details.get("message") or details.get("trace") or raw_status)
        parameters = payload.get("parameters", [])
        parameter_items = cast(list[Any], parameters) if isinstance(parameters, list) else []
        safe_parameters = [
            {
                "name": str(cast(dict[str, Any], item).get("name", "")),
                "value": str(cast(dict[str, Any], item).get("value", "")),
            }
            for item in parameter_items
            if isinstance(item, dict)
        ]
        event = make_json_event(
            context=context,
            format_name=self.format_name,
            suite_name=context.suite_name,
            classname=classname,
            name=name.strip(),
            attempt=attempt,
            status=status,
            source_id=test_key,
            started_at=started,
            duration_ms=duration,
            tags=tags,
            metadata={
                "allure_status": raw_status,
                "allure_uuid": payload.get("uuid"),
                "allure_labels": payload.get("labels", []),
                "parameters": safe_parameters,
                **{key: value for key, value in dimensions.items() if value},
            },
            error_type=str(details.get("message") or "AllureFailure"),
            error_message=message,
            stack_trace=str(details.get("trace")) if details.get("trace") else None,
        )
        events: list[EventSchemaV1] = [event]
        return ImportResult(run=imported_run(context, events), events=events)
