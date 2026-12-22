"""Importer for the common Cucumber JSON report format."""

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
from qamesh.core.importers.json_support import make_json_event


def _tag_values(raw: object) -> list[str]:
    if not isinstance(raw, list):
        return []
    items = cast(list[Any], raw)
    return sorted(
        {
            value.strip()
            for item in items
            if isinstance(item, dict)
            and isinstance((value := cast(dict[str, Any], item).get("name")), str)
            and value.strip()
        }
    )


def _scenario_status(steps: list[object]) -> tuple[EventStatus, str, str, list[dict[str, str]]]:
    statuses: list[str] = []
    details: list[dict[str, str]] = []
    for raw_step in steps:
        if not isinstance(raw_step, dict):
            continue
        step = cast(dict[str, Any], raw_step)
        result = step.get("result", {})
        result = cast(dict[str, Any], result) if isinstance(result, dict) else {}
        status = str(result.get("status", "skipped")).lower()
        statuses.append(status)
        text = step.get("name")
        details.append({"name": str(text or ""), "status": status})
    if "failed" in statuses:
        return EventStatus.FAILED, "CucumberFailure", "A Cucumber step failed.", details
    if "ambiguous" in statuses or "undefined" in statuses:
        return (
            EventStatus.ERROR,
            "CucumberUndefinedStep",
            "A Cucumber step is undefined or ambiguous.",
            details,
        )
    if "pending" in statuses:
        return EventStatus.WARN, "CucumberPendingStep", "A Cucumber step is pending.", details
    if "skipped" in statuses:
        return EventStatus.SKIPPED, "CucumberSkipped", "A Cucumber step was skipped.", details
    if statuses and all(status == "passed" for status in statuses):
        return EventStatus.PASSED, "", "", details
    raise ImportErrorBase("Cucumber scenario has no recognized step outcomes")


class CucumberJSONImporter:
    """Import feature/scenario results, tags, source identity, and step outcome summaries."""

    format_name = "cucumber-json"

    def parse(self, path: Path, context: ImportContext) -> ImportResult:
        raw_payload = read_safe_json(path, max_file_size=context.max_file_size)
        if not isinstance(raw_payload, list):
            raise ImportErrorBase("Cucumber JSON root must be a feature array")
        payload = cast(list[Any], raw_payload)
        events: list[EventSchemaV1] = []
        for raw_feature in payload:
            if not isinstance(raw_feature, dict):
                raise ImportErrorBase("Cucumber feature entries must be objects")
            feature = cast(dict[str, Any], raw_feature)
            feature_name = str(feature.get("name") or "feature").strip()
            feature_uri = str(feature.get("uri") or "").strip()
            feature_tags = _tag_values(feature.get("tags"))
            elements = feature.get("elements", [])
            if not isinstance(elements, list):
                raise ImportErrorBase("Cucumber feature elements must be an array")
            for raw_element in cast(list[Any], elements):
                if not isinstance(raw_element, dict):
                    raise ImportErrorBase("Cucumber scenario entries must be objects")
                element = cast(dict[str, Any], raw_element)
                kind = str(element.get("type", "scenario")).lower()
                if kind not in {"scenario", "scenario_outline", "scenario outline"}:
                    continue
                scenario_name = str(element.get("name") or "").strip()
                if not scenario_name:
                    raise ImportErrorBase("Cucumber scenario is missing its name")
                scenario_tags = _tag_values(element.get("tags"))
                tags = sorted(set(feature_tags + scenario_tags))
                raw_steps = element.get("steps", [])
                if not isinstance(raw_steps, list):
                    raise ImportErrorBase("Cucumber scenario steps must be an array")
                status, error_type, message, step_summary = _scenario_status(
                    cast(list[Any], raw_steps)
                )
                source_id = str(element.get("id") or "").strip() or None
                classname = feature_uri or feature_name
                attempt = next_attempt(context, classname, scenario_name)
                line = element.get("line")
                events.append(
                    make_json_event(
                        context=context,
                        format_name=self.format_name,
                        suite_name=context.suite_name,
                        classname=classname,
                        name=scenario_name,
                        attempt=attempt,
                        status=status,
                        source_id=source_id,
                        tags=tags,
                        metadata={
                            "feature_name": feature_name,
                            "feature_uri": feature_uri,
                            "scenario_line": line,
                            "step_outcomes": step_summary,
                        },
                        error_type=error_type or None,
                        error_message=message
                        if status in {EventStatus.FAILED, EventStatus.ERROR}
                        else None,
                    )
                )
                if len(events) > 500_000:
                    raise ImportErrorBase("Cucumber JSON contains more than 500000 scenarios")
        if not events:
            raise ImportErrorBase("Cucumber JSON contains no scenarios")
        return ImportResult(run=imported_run(context, events), events=events)
